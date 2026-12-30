"""Limited ONVIF pan/tilt. All service calls stay on the validated camera address."""
import re
import time
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from akealens_motion import soap

DEVICE = 'http://www.onvif.org/ver10/device/wsdl'
MEDIA = 'http://www.onvif.org/ver10/media/wsdl'
PTZ = 'http://www.onvif.org/ver20/ptz/wsdl'
SCHEMA = 'http://www.onvif.org/ver10/schema'
# The C200 in this installation reports horizontal PTZ axes reversed.
DIRECTIONS = {'left': (0.5, 0), 'right': (-0.5, 0), 'up': (0, 0.5), 'down': (0, -0.5)}


class Released(InterruptedError):
    """The operator released a hold before any move reached the camera."""


def oriented_direction(direction, inverted=False):
    if direction not in DIRECTIONS:
        raise ValueError('Invalid PTZ direction')
    return {'up':'down','down':'up','left':'right','right':'left'}[direction] if inverted else direction


def xml_reply(text):
    match = re.search(r'<(?:[\w.-]+:)?Envelope\b', text)
    if not match:
        raise ValueError('Missing SOAP envelope')
    return ET.fromstring(text[match.start():].strip())


def endpoint(ctx, caps, kind):
    item = caps.find(f'.//{{*}}Capabilities/{{*}}{kind}/{{*}}XAddr')
    if item is None or not item.text:
        raise ValueError(f'No {kind} service advertised')
    path = urlsplit(item.text.strip()).path
    if not path.startswith('/') or path.startswith('//') or any(ord(c) <= 32 for c in path):
        raise ValueError('Invalid service path')
    return f'http://{ctx.onvif_netloc}{path}'


def discover(ctx, call):
    caps = xml_reply(call(ctx, f'http://{ctx.onvif_netloc}/onvif/device_service',
                         f'<GetCapabilities xmlns="{DEVICE}"><Category>All</Category></GetCapabilities>', timeout=4))
    media = endpoint(ctx, caps, 'Media')
    ptz = endpoint(ctx, caps, 'PTZ')
    profiles = xml_reply(call(ctx, media, f'<GetProfiles xmlns="{MEDIA}"/>', timeout=4))
    for profile in profiles.findall('.//{*}Profiles'):
        config = profile.find('{*}PTZConfiguration')
        if config is not None and profile.get('token'):
            relative = config.findtext('{*}DefaultRelativePanTiltTranslationSpace', '')
            return ptz, escape(profile.get('token')), relative
    raise ValueError('No PTZ-enabled media profile')


def move_camera(ctx, direction, call=soap, sleep=time.sleep, *, fine=False, hold=False,
                cancelled=None, allowed=lambda: True):
    x, y = DIRECTIONS[direction]
    service, token, relative = discover(ctx, call)
    profile = f'<ProfileToken>{token}</ProfileToken>'
    ns = f'xmlns="{PTZ}" xmlns:tt="{SCHEMA}"'
    if not allowed():
        raise InterruptedError
    if cancelled and cancelled.is_set():
        raise Released
    scale = .05 if fine else .24
    if not hold and relative.endswith('/TranslationGenericSpace'):
        body = (f'<RelativeMove {ns}>{profile}<Translation>'
                f'<tt:PanTilt x="{x * scale}" y="{y * scale}"/>'
                '</Translation></RelativeMove>')
        call(ctx, service, body, timeout=4)
        return
    body = (f'<ContinuousMove {ns}>{profile}<Velocity>'
            f'<tt:PanTilt x="{x}" y="{y}"/></Velocity>'
            '<Timeout>PT1S</Timeout></ContinuousMove>')
    try:
        call(ctx, service, body, timeout=4)
        duration = .09 if fine else .35
        if cancelled is None:
            sleep(duration)
        else:
            cancelled.wait(duration)
    finally:
        # Also send Stop even if the response to the move was lost.
        call(ctx, service, f'<Stop {ns}>{profile}<PanTilt>true</PanTilt><Zoom>false</Zoom></Stop>', timeout=4)
