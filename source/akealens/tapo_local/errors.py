# Adapted from pytapo 3.4.43. See /app/licenses/pytapo-MIT.txt.
RETRY_BACKOFF_SECONDS = 1
TRANSIENT_REQUEST_RETRIES = 1

RETRYABLE_ERROR_CODES = {
    1002,  # TRANSPORT_NOT_AVAILABLE_ERROR
    1112,  # HTTP_TRANSPORT_FAILED_ERROR
    -1,  # COMMON_FAILED_ERROR (e.g., "Check tapo tag failed")
    -1001,  # UNSPECIFIC_ERROR
    9999,  # SESSION_TIMEOUT_ERROR
    -40401,  # SESSION_EXPIRED
    -40413,  # INVALID_NONCE
    -40421,  #
    -40210,  # PROTOCOL_FORMAT_ERROR
}

AUTH_ERROR_CODES = {
    -1501,  # LOGIN_ERROR
    1111,  # LOGIN_FAILED_ERROR
    -1005,  # AES_DECODE_FAIL_ERROR
    1100,  # HAND_SHAKE_FAILED_ERROR
    1003,  # TRANSPORT_UNKNOWN_CREDENTIALS_ERROR
    -40412,  # HOMEKIT_LOGIN_FAIL
}


class CameraError(Exception):
    """A sanitized failure; never put wire data or credential material in its message."""

    message_key = 'camera_info_protocol'

    def __init__(self):
        super().__init__(self.message_key)


class ProtocolError(CameraError):
    pass


class AuthenticationFailure(CameraError):
    message_key = 'camera_info_auth_failed'


class ConnectionFailure(CameraError):
    message_key = 'camera_info_connectivity'


class TimeoutFailure(CameraError):
    message_key = 'camera_info_timeout'


class Lockout(CameraError):
    message_key = 'camera_info_lockout'

    def __init__(self, seconds=None):
        self.retry_after = safe_retry_delay(seconds)
        super().__init__()


class SettingRejected(CameraError, ValueError):
    """An individual RPC was rejected, not necessarily because it is unsupported."""

    message_key = 'camera_info_unavailable'


class UnsupportedSetting(SettingRejected):
    pass


def read_request(request):
    """Only known read requests may be retried after a lost transport reply."""
    commands = (request.get('params', {}).get('requests', [])
                if request.get('method') == 'multipleRequest' else [request])
    return bool(commands) and all(str(command.get('method', '')).startswith('get') for command in commands)


# Only report a bounded, positive whole number supplied by the camera. Do not
# guess, clamp, or expose arbitrary values from a response.
def safe_retry_delay(value):
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 6:
        value = int(value)
    return value if type(value) is int and 0 < value <= 604800 else None


def reject_redirect(status_code):
    if 300 <= status_code < 400:
        raise ProtocolError()



def check_http_auth(response):
    """Honor gateway rate limiting and authentication failures even without JSON."""
    reject_redirect(response.status_code)
    if response.status_code == 429:
        try:
            check_lockout(response.json())
        except ValueError:
            pass
        raise Lockout(safe_retry_delay(response.headers.get('Retry-After')))
    if response.status_code == 401:
        try:
            check_lockout(response.json())
        except ValueError:
            pass
        raise AuthenticationFailure()

def object_or_empty(value):
    return value if isinstance(value, dict) else {}


def error_code(response):
    value = object_or_empty(response).get('error_code', 0)
    if type(value) is int:
        return value
    if isinstance(value, str) and len(value) <= 10:
        digits = value[1:] if value.startswith('-') else value
        if digits.isascii() and digits.isdigit():
            return int(value)
    raise ProtocolError()


def check_lockout(response):
    """Recognize explicit device blocking or a reported login cooldown."""
    response = object_or_empty(response)
    holders = (response, object_or_empty(response.get('error_info')),
               object_or_empty(response.get('data')),
               object_or_empty(object_or_empty(response.get('result')).get('data')))
    blocked = any(holder.get(field) in (-40404, '-40404')
                  for holder in holders for field in ('error_code', 'code'))
    failed = response.get('error_code') not in (None, 0, '0')
    for index, holder in enumerate(holders):
        # sec_left is a known login error field, not a general RPC timer.
        if blocked or failed or index == 1 or {'time', 'max_time'} <= holder.keys():
            seconds = safe_retry_delay(holder.get('sec_left'))
            if seconds is not None:
                raise Lockout(seconds)
    if blocked:
        raise Lockout()


def check_authentication(response):
    """Use explicit login/username failures, not ambiguous crypto/session codes."""
    response = object_or_empty(response)
    if error_code(response) in (-40411, -1501, 1111):
        raise AuthenticationFailure()
    for holder in (object_or_empty(response.get('data')),
                   object_or_empty(object_or_empty(response.get('result')).get('data'))):
        if holder.get('code') in (-40411, '-40411'):
            raise AuthenticationFailure()


def check_rpc(response, *, setting=False):
    if not isinstance(response, dict):
        raise ProtocolError()
    check_lockout(response)
    check_authentication(response)
    code = error_code(response)
    if code == 0:
        return
    if code in (-1002, -40106):
        raise UnsupportedSetting()
    # A well-formed individual rejection can be hidden as unreadable; session
    # and transport failures must not masquerade as unsupported settings.
    if setting and code not in (RETRYABLE_ERROR_CODES - {-1, -1001}) | AUTH_ERROR_CODES:
        raise SettingRejected()
    raise ProtocolError()
