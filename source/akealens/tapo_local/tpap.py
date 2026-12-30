# Adapted from pytapo 3.4.43. See /app/licenses/pytapo-MIT.txt.
"""TPAP transport: the SPAKE2+ login and AES-128-CCM "/stok=<stok>/ds" channel
that recent Tapo camera firmware uses instead of the encrypt_type 3 login.

Cameras on this firmware answer the old login with error -40211. They advertise
it in `login/discover` as {"tpap": {"pake": [2], ...}}. Protocol write-up:
https://github.com/freeKC/tapo-v4-protocol
"""

import asyncio
import base64
import json
import os
import struct
import time

import requests
from Crypto.Cipher import AES

from .constants import CONNECTION_TIMEOUT
from .errors import (AuthenticationFailure, CameraError, ProtocolError, UnsupportedSetting, check_authentication,
                     check_http_auth, check_lockout, error_code, object_or_empty)
from .spake2p import (
    Spake2pClient,
    apply_extra_crypt,
    md5_hex,
    sha256_hex_upper,
)

# The camera user is always the literal "admin", sent hashed the way the app does
# (libtapocameranetwork j2.u): sha256 upper hex if user_hash_type == 1, else md5 hex.
CAMERA_USER = "admin"
SESSION_ERRORS = (-40401, -40421)
# Keep using a session until it has really expired, as the app does
# (KasaTpapSessionCacheProvider): there is no benefit in renewing early.
RENEW_BEFORE_EXPIRY_SECONDS = 0
# A Tapo C200 (fw 1.4.6) refuses the first pake_share after a session ends
# with -40401 and accepts the same credential a few seconds later. Re-logins
# therefore retry the known-good passcode once instead of trying another one.
RELOGIN_RETRY_DELAY_SECONDS = 2


# None is an inconclusive but already completed discovery.
_NOT_DISCOVERED = object()


class TpapError(ProtocolError):
    def __init__(self, code):
        super().__init__()
        self.code = code


def discover_login(host, controlPort=443, timeout=CONNECTION_TIMEOUT):
    """Return the camera's reply to the discover request (a dict), or None.

    On cameras with the encrypt_type 3 login this reply is already a login-phase
    answer, so it counts towards the camera's lockout like any other.
    """
    try:
        response = requests.post(
            f"https://{host}:{controlPort}/",
            json={"method": "login", "params": {"sub_method": "discover"}},
            verify=False,
            timeout=timeout,
            allow_redirects=False,
        )
        check_http_auth(response)
        res = response.json()
    except (requests.RequestException, ValueError):
        return None
    check_lockout(res)
    return res if isinstance(res, dict) else None


def tpap_from_discover(res):
    """The camera's tpap info (dict) if the discover reply offers TPAP login."""
    tpap = object_or_empty(object_or_empty(res).get("result")).get("tpap")
    if isinstance(tpap, dict) and isinstance(tpap.get("pake"), list) and 2 in tpap["pake"]:
        return tpap
    return None


def legacy_login_offered(res):
    """True if the discover reply says the encrypt_type 3 login is available."""
    if not isinstance(res, dict) or res.get("error_code") != -40413:
        return False
    data = object_or_empty(res.get("result")).get("data")
    return isinstance(data, dict) and isinstance(data.get("encrypt_type"), (list, str)) and "3" in data["encrypt_type"]


def discover_tpap(host, controlPort=443, timeout=CONNECTION_TIMEOUT):
    """Return the camera's tpap info (dict) if it offers the TPAP password login."""
    return tpap_from_discover(discover_login(host, controlPort, timeout))


def rejects_legacy_login(host, controlPort=443, timeout=CONNECTION_TIMEOUT):
    """True if the camera answers the encrypt_type 3 login probe with -40211.

    Some TPAP cameras (e.g. C510W fw 1.3.4) refuse login/discover with -40209 and
    only advertise the new login over UDP discovery. They still answer the probe
    the old transport sends first with -40211. The probe carries no password, but
    cameras with the encrypt_type 3 login still count it towards their lockout
    (their reply carries time/max_time), so only send it when discover did not
    already say that login is available (see legacy_login_offered).
    """
    try:
        response = requests.post(
            f"https://{host}:{controlPort}/",
            json={
                "method": "login",
                "params": {
                    "encrypt_type": "3",
                    "username": CAMERA_USER,
                    "cnonce": os.urandom(8).hex().upper(),
                },
            },
            verify=False,
            timeout=timeout,
            allow_redirects=False,
        )
        check_http_auth(response)
        res = response.json()
    except (requests.RequestException, ValueError):
        return False
    check_lockout(res)
    return isinstance(res, dict) and res.get("error_code") == -40211


class Tpap:
    def __init__(
        self,
        host,
        controlPort,
        user,
        password,
        cloudPassword="",
        discovery=_NOT_DISCOVERED,
    ):
        self.host = host
        self.controlPort = controlPort or 443
        # TPAP authenticates with the TP-Link cloud password, not the camera account.
        self.password = cloudPassword or password
        self.baseUrl = f"https://{host}:{self.controlPort}"
        self.session = requests.Session()
        self.session.verify = False
        self.tpapInfo = None if discovery is _NOT_DISCOVERED else (tpap_from_discover(discovery) or {})
        self.stok = None
        self.seq = None
        self.key = None
        self.nonce = None
        self.expiresAt = 0.0
        # Which passcode worked last time, so a re-login does not spend a failed
        # attempt (they count towards the camera's lockout) on a known-bad one.
        self.passcodeIndex = None
        self._lock = None

    # -- transport interface --------------------------------------------------
    async def authenticate(self, retry=False):
        async with self._getLock():
            if not self._loggedIn():
                self._login()
            return True

    async def send(self, request, retry=0):
        async with self._getLock():
            return self._sendSync(request)

    async def close(self):
        self._dropSession()
        self.session.close()

    # -- helpers --------------------------------------------------------------
    def _getLock(self):
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    def _headers(self, contentType):
        return {
            "requestByApp": "true",
            "Referer": self.baseUrl,
            "User-Agent": "Tapo CameraClient Android",
            "Content-Type": contentType,
            "Accept": contentType,
        }

    def _postLogin(self, params):
        res = self.session.post(
            self.baseUrl + "/",
            data=json.dumps({"method": "login", "params": params}),
            headers=self._headers("application/json"),
            timeout=CONNECTION_TIMEOUT,
            verify=False,
            allow_redirects=False,
        )
        check_http_auth(res)
        response = res.json()
        if not isinstance(response, dict):
            raise ProtocolError()
        check_lockout(response)
        check_authentication(response)
        return response

    def _loggedIn(self):
        return (
            self.stok is not None
            and time.time() < self.expiresAt - RENEW_BEFORE_EXPIRY_SECONDS
        )

    def _dropSession(self):
        self.stok = self.key = self.nonce = self.seq = None
        self.expiresAt = 0.0

    def _username(self):
        if (self.tpapInfo or {}).get("user_hash_type") == 1:
            return sha256_hex_upper(CAMERA_USER)
        return md5_hex(CAMERA_USER)

    def _passcodes(self):
        # Same candidates and order as the app (j2.s, pake 2), without the local
        # access token which only the TP-Link cloud can supply.
        return [md5_hex(self.password), sha256_hex_upper(self.password)]

    # -- login ----------------------------------------------------------------
    def _login(self):
        # An empty password never reaches the camera: failed attempts count
        # towards its lockout.
        if not self.password:
            raise AuthenticationFailure()
        if self.tpapInfo is None:
            self.tpapInfo = discover_tpap(self.host, self.controlPort) or {}
        passcodes = self._passcodes()
        if self.passcodeIndex is not None:
            # Re-login: only the passcode that worked before (never spend a failed
            # attempt on a known-bad one), retried once for the refusal above.
            attempts = [self.passcodeIndex, self.passcodeIndex]
        else:
            attempts = list(range(len(passcodes)))  # first login: the app's order
        lastError = None
        for number, index in enumerate(attempts):
            if number and index == attempts[number - 1]:
                time.sleep(RELOGIN_RETRY_DELAY_SECONDS)
            try:
                self._loginWith(passcodes[index])
                self.passcodeIndex = index
                return
            except TpapError as err:
                lastError = err
                if err.code != -40401:  # only a refused passcode is worth a retry
                    raise
        # -40401 can also mean an expired session; do not diagnose bad
        # credentials solely from this ambiguous response.
        raise ProtocolError() from lastError

    def _loginWith(self, passcode):
        userRandom = base64.b64encode(os.urandom(32)).decode()
        register = self._postLogin(
            {
                "sub_method": "pake_register",
                "username": self._username(),
                "user_random": userRandom,
                "cipher_suites": [1],
                "encryption": ["aes_128_ccm"],
                "passcode_type": "userpw",
            }
        )
        if not isinstance(register.get("result"), dict):
            raise TpapError(error_code(register))
        result = register["result"]
        credential = apply_extra_crypt(passcode, result.get("extra_crypt"))
        client = Spake2pClient(
            result, userRandom, credential, int.from_bytes(os.urandom(32), "big")
        )
        share = self._postLogin(
            {
                "sub_method": "pake_share",
                "user_share": base64.b64encode(client.Xb).decode(),
                "user_confirm": base64.b64encode(client.user_confirm).decode(),
            }
        )
        if not isinstance(share.get("result"), dict):
            raise TpapError(error_code(share))
        shareResult = share["result"]
        if not client.device_confirm_ok(base64.b64decode(shareResult["dev_confirm"])):
            raise ProtocolError()
        self.key, self.nonce = client.session_key_and_nonce()
        self.stok = shareResult["stok"]
        self.seq = int(shareResult["start_seq"])
        self.expiresAt = time.time() + int(shareResult.get("expired") or 3600)

    # -- encrypted channel ----------------------------------------------------
    def _sendSync(self, request):
        from .errors import read_request
        # The /ds channel only takes multipleRequest; wrap single calls and hand
        # back the single response so callers see the same shape as before.
        single = request.get("method") != "multipleRequest"
        inner = (
            {"method": "multipleRequest", "params": {"requests": [request]}}
            if single
            else request
        )
        payload = json.dumps(inner, separators=(",", ":")).encode()
        for attempt in ((0, 1) if read_request(inner) else (1,)):
            try:
                if not self._loggedIn():
                    self._login()
                response = self._roundTrip(payload)
                break
            except TpapError as err:
                self._dropSession()  # a refused request ends the session camera-side
                if attempt or err.code not in SESSION_ERRORS:
                    raise
            except CameraError:
                self._dropSession()
                raise
            except requests.RequestException:
                self._dropSession()
                if attempt:
                    raise
        if single:
            responses = (response.get("result") or {}).get("responses") or []
            if responses:
                return responses[0]
        return response

    def _nonceFor(self, seq):
        return self.nonce[:8] + struct.pack(">I", seq & 0xFFFFFFFF)

    def _roundTrip(self, payload):
        seq = self.seq
        self.seq += 1
        cipher = AES.new(self.key, AES.MODE_CCM, nonce=self._nonceFor(seq), mac_len=16)
        body = (
            struct.pack(">I", seq & 0xFFFFFFFF)
            + cipher.encrypt(payload)
            + cipher.digest()
        )
        res = self.session.post(
            f"{self.baseUrl}/stok={self.stok}/ds",
            data=body,
            headers=self._headers("application/octet-stream"),
            timeout=CONNECTION_TIMEOUT,
            verify=False,
            allow_redirects=False,
        )
        check_http_auth(res)
        raw = res.content
        if raw[:1] == b"{":  # refused before decryption, sent in plain JSON
            try:
                response = json.loads(raw)
            except ValueError:
                raise ProtocolError() from None
            if not isinstance(response, dict):
                raise ProtocolError()
            check_lockout(response)
            check_authentication(response)
            code = error_code(response)
            if code in (-1002, -40106):
                raise UnsupportedSetting()
            raise TpapError(code)
        if len(raw) < 20:
            raise ProtocolError()
        replySeq = struct.unpack(">I", raw[:4])[0]
        decipher = AES.new(
            self.key, AES.MODE_CCM, nonce=self._nonceFor(replySeq), mac_len=16
        )
        try:
            plain = decipher.decrypt_and_verify(raw[4:-16], raw[-16:])
        except ValueError as err:
            raise ProtocolError() from err
        return json.loads(plain)
