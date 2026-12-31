"""Position feedback in the ONVIF generic absolute pan/tilt space."""
import math
import time

from xml.sax.saxutils import escape

from .onvif_transport import soap
from .ptz import discover, NoMotionProfile, profile_for_motion, PTZ, SCHEMA, xml_reply


class Unconfirmed(Exception):
    pass


def point(values):
    if (not isinstance(values, (tuple, list)) or len(values) != 2
            or any(type(v) not in (int, float) or not math.isfinite(v) or abs(v) > 1 for v in values)):
        raise Unconfirmed
    return list(values)


def close(a, b):
    return max(abs(x-y) for x, y in zip(a, b)) <= .0005


class Positioning:
    def __init__(self, ctx, profile=None):
        self.ctx = ctx
        self.service, self.token = profile or discover(ctx, soap)[:2]

    def command(self, name, body=''):
        request = (f'<{name} xmlns="{PTZ}" xmlns:tt="{SCHEMA}">'
                   f'<ProfileToken>{self.token}</ProfileToken>{body}</{name}>')
        reply = xml_reply(soap(self.ctx, self.service, request, timeout=3))
        response = reply.find('.//{*}' + name + 'Response')
        if response is None:
            raise Unconfirmed
        return response

    def sample(self):
        reply = self.command('GetStatus')
        status = reply.findtext('.//{*}MoveStatus/{*}PanTilt', 'UNKNOWN')
        axis = reply.find('.//{*}Position/{*}PanTilt')
        if axis is None or (axis.get('space') and not axis.get('space').endswith('/PositionGenericSpace')):
            raise Unconfirmed
        return point([float(axis.attrib[k]) for k in ('x', 'y')]), status.strip().upper()

    def stable(self, target=None):
        # C200/C210 may report UNKNOWN even at rest. Never treat that
        # response alone as evidence of a stop, or save a single sample.
        previous = None
        for _ in range(9):
            current, status = self.sample()
            if status not in ('IDLE', 'UNKNOWN'):
                previous = None
            elif previous and close(previous, current) and (target is None or close(target, current)):
                return current
            else:
                previous = current
            time.sleep(.32)
        raise Unconfirmed

    def go(self, target, allowed):
        x, y = point(target)
        if not allowed():
            raise InterruptedError
        try:
            self.command('AbsoluteMove', f'<Position><tt:PanTilt x="{x}" y="{y}"/></Position>')
            time.sleep(.4)
            return self.stable(target)
        except Exception:
            self.command('Stop', '<PanTilt>true</PanTilt><Zoom>false</Zoom>')
            raise


def home_return_defaults():
    """Return policy for a newly established fixed Home."""
    return dict(delay=60, reconnect=True)


def setup_home(ctx, services):
    """One read-only attempt before the camera can receive operator moves."""
    media, service = services
    cfg = dict(mode='fixed', revision=1, **home_return_defaults())
    try:
        token, config = profile_for_motion(ctx, soap, media)
        # ONVIF spells this field "PantTilt". Some devices use "PanTilt".
        space = (config.findtext('{*}DefaultAbsolutePantTiltPositionSpace')
                 or config.findtext('{*}DefaultAbsolutePanTiltPositionSpace'))
        generic = '/PositionGenericSpace'
        if space and not space.strip().endswith(generic):
            return None
        if not space:
            identity = escape(config.attrib['token'])
            body = (f'<GetConfigurationOptions xmlns="{PTZ}"><ConfigurationToken>{identity}'
                    '</ConfigurationToken></GetConfigurationOptions>')
            options = xml_reply(soap(ctx, service, body, timeout=3))
            spaces = options.find('.//{*}Spaces')
            if spaces is None:
                raise Unconfirmed
            if not any((v.text or '').strip().endswith(generic)
                       for v in spaces.findall('{*}AbsolutePanTiltPositionSpace/{*}URI')):
                return None
        cfg['fixed'] = Positioning(ctx, (service, token)).stable()
    except NoMotionProfile:
        return None
    except Exception:
        # Failed feedback must not prevent recording or silently teach a
        # later operator's position. The editor will request Set home.
        pass
    return cfg
