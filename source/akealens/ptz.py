"""Limited ONVIF pan/tilt. All service calls stay on the validated camera address."""
import re
import time
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from .onvif_transport import soap

DEVICE = 'http://www.onvif.org/ver10/device/wsdl'
MEDIA = 'http://www.onvif.org/ver10/media/wsdl'
PTZ = 'http://www.onvif.org/ver20/ptz/wsdl'
SCHEMA = 'http://www.onvif.org/ver10/schema'
# The C200 in this installation reports horizontal PTZ axes reversed.
DIRECTIONS = {'left': (0.5, 0), 'right': (-0.5, 0), 'up': (0, 0.5), 'down': (0, -0.5)}


class Released(InterruptedError):
    """The operator released a hold before any move reached the camera."""


class NoMotionProfile(ValueError):
    """Media profiles were returned, none with a usable PTZ configuration."""


class UnknownDirection(Exception):
    """A velocity command would rely on an unidentified camera."""


def oriented_direction(direction, inverted=False):
    if direction not in DIRECTIONS:
        raise ValueError('Invalid PTZ direction')
    return {'up':'down','down':'up','left':'right','right':'left'}[direction] if inverted else direction


def velocity_axis(data):
    """Axis to reverse for velocity only, relative to the verified tap.

    Both tested Tapos advertise generic spaces and report Reverse and EFlip
    OFF. The Tapo image setting is independent of Akealens' user preference.
    Do not apply a camera-specific correction to arbitrary ONVIF cameras.
    """
    if isinstance(data, dict) and isinstance(data.get('info'), dict) and tapo_ptz(data['info'].get('model')):
        return {'center': 'y', 'off': 'x'}.get(str(data.get('flip')))
    return None


def tapo_ptz(model):
    return str(model).strip().upper().removeprefix('TAPO ') in ('C200', 'C210')


class VelocityIdentity:
    """An owner-side, per-camera cache. The channel serializes lookups."""

    fingerprint = None
    expires = 0
    tapo = None

    def axis(self, ctx, call, fingerprint, inverted):
        now = time.monotonic()
        endpoint_key = (fingerprint, ctx.onvif_netloc)
        if self.fingerprint != endpoint_key or now >= self.expires:
            # This is an ordinary authenticated ONVIF request. Never start a
            # vendor session or use viewer-supplied identity or orientation.
            try:
                reply = xml_reply(call(ctx, f'http://{ctx.onvif_netloc}/onvif/device_service',
                                       f'<GetDeviceInformation xmlns="{DEVICE}"/>', timeout=2))
                node = reply.find('.//{*}GetDeviceInformationResponse')
                if node is None:
                    raise ValueError
                maker = node.findtext('{*}Manufacturer', '').strip().lower()
                model = node.findtext('{*}Model', '').strip()
                if not maker or not model:
                    raise ValueError
                self.tapo = maker in ('tp-link', 'tp-link technologies co., ltd.', 'tapo') and tapo_ptz(model)
            except (OSError, RuntimeError, ValueError, ET.ParseError):
                self.tapo = None
            self.fingerprint = endpoint_key
            self.expires = now + (30 if self.tapo is None else 900)
        if self.tapo is None:
            raise UnknownDirection
        # Only for the two measured models, assume image rotation matches
        # the owner's mounting preference when no current flip is available.
        if self.tapo:
            return 'y' if inverted else 'x'
        return None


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
    token, config = profile_for_motion(ctx, call, media)
    return ptz, token, config.findtext('{*}DefaultRelativePanTiltTranslationSpace', '')


def profile_for_motion(ctx, call, media):
    profiles = xml_reply(call(ctx, media, f'<GetProfiles xmlns="{MEDIA}"/>', timeout=4))
    for profile in profiles.findall('.//{*}Profiles'):
        config = profile.find('{*}PTZConfiguration')
        if config is not None and profile.get('token'):
            return escape(profile.get('token')), config
    raise NoMotionProfile('No PTZ-enabled media profile')


def move_camera(ctx, direction, call=soap, sleep=time.sleep, *, fine=False, hold=False,
                cancelled=None, allowed=lambda: True, sustain=None, reverse_velocity=None,
                on_dispatch=lambda: None, resolve_velocity=None):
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
        on_dispatch()
        call(ctx, service, body, timeout=4)
        return
    # Applies to a held direction AND the short fallback on a profile
    # without relative translation. Never alter the relative step above.
    if resolve_velocity:
        reverse_velocity = resolve_velocity(ctx, call)
        if not allowed():
            raise InterruptedError
        if cancelled and cancelled.is_set():
            raise Released
    if reverse_velocity == 'x':
        x = -x
    elif reverse_velocity == 'y':
        y = -y
    if sustain and fine:
        # The tested devices quantize 0.25–0.35 to one usable low
        # speed. 0.15 barely moves the C200. The outer ring uses 0.50.
        x, y = x * .6, y * .6
    body = (f'<ContinuousMove {ns}>{profile}<Velocity>'
            f'<tt:PanTilt x="{x}" y="{y}"/></Velocity>'
            '<Timeout>PT1S</Timeout></ContinuousMove>')
    if sustain and not sustain():
        raise Released
    on_dispatch()
    try:
        if sustain is None:
            call(ctx, service, body, timeout=4)
            duration = .09 if fine else .35
            if cancelled is None:
                sleep(duration)
            else:
                cancelled.wait(duration)
            return
        # Renew the same bounded velocity before the device timer elapses.
        # A missed renewal must never start a second ride on a late reply.
        while True:
            sent = time.monotonic()
            call(ctx, service, body, timeout=.85)
            wait = max(0, sent + .45 - time.monotonic())
            if cancelled.wait(min(wait, sustain())):
                break
            if not allowed() or time.monotonic() - sent >= .9:
                raise InterruptedError
            if not sustain() or cancelled.is_set():
                break
    finally:
        # Also send Stop even if the response to the move was lost.
        call(ctx, service, f'<Stop {ns}>{profile}<PanTilt>true</PanTilt><Zoom>false</Zoom></Stop>', timeout=4)
