"""KLAP transport selection adapted from pytapo 3.4.43 (MIT)."""
import json

import aiohttp
from kasa import Credentials, DeviceConfig
from kasa.exceptions import AuthenticationError, KasaException, _ConnectionError
from kasa.transports import KlapTransport as KasaKlap, KlapTransportV2 as KasaKlapV2

from .errors import (AuthenticationFailure, ConnectionFailure, ProtocolError,
                     TimeoutFailure, Lockout, reject_redirect, safe_retry_delay)


async def _reject_redirect(session, context, params):
    # python-kasa 0.13 accepts a custom aiohttp session but does not expose
    # allow_redirects on its HttpClient.post. Reject before aiohttp follows,
    # including same-host redirects; also reject 3xx without a Location.
    status = params.response.status
    reject_redirect(status)
    if status == 429:
        raise Lockout(safe_retry_delay(params.response.headers.get('Retry-After')))
    if status == 401:
        raise AuthenticationFailure()


def _http_client():
    trace = aiohttp.TraceConfig()
    trace.on_request_redirect.append(_reject_redirect)
    trace.on_request_end.append(_reject_redirect)
    return aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True, quote_cookie=False),
                                 trace_configs=[trace], trust_env=False)


def _failure(exc):
    if isinstance(exc, AuthenticationError):
        return AuthenticationFailure()
    if isinstance(exc, TimeoutError):
        return TimeoutFailure()
    if isinstance(exc, _ConnectionError):
        return ConnectionFailure()
    return ProtocolError()



class ConfiguredCredentials:
    async def perform_handshake2(self, local_seed, remote_seed, auth_hash):
        # kasa also recognizes factory and blank challenges. Never send proofs
        # for these if they differ from the configured camera credentials.
        if auth_hash != self._local_auth_hash:
            raise AuthenticationFailure()
        return await super().perform_handshake2(local_seed, remote_seed, auth_hash)


class KlapTransport(ConfiguredCredentials, KasaKlap):
    pass


class KlapTransportV2(ConfiguredCredentials, KasaKlapV2):
    pass

class Klap:
    def __init__(self, host, port, user, password):
        self.config = DeviceConfig(host, port_override=port, credentials=Credentials(user, password))
        self.session = None

    async def authenticate(self):
        for transport in (KlapTransport, KlapTransportV2):
            self.config.http_client = _http_client()
            self.session = transport(config=self.config)
            try:
                await self.session.perform_handshake()
                return
            except AuthenticationError:
                await self.close()
                if transport is KlapTransportV2:
                    raise AuthenticationFailure() from None
            except KasaException as exc:
                raise _failure(exc) from None

    async def send(self, request):
        try:
            return await self.session.send(json.dumps(request))
        except KasaException as exc:
            raise _failure(exc) from None

    async def close(self):
        try:
            if self.session is not None:
                await self.session.close()
                self.session = None
        finally:
            if self.config.http_client is not None:
                await self.config.http_client.close()
                self.config.http_client = None
