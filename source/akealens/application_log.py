"""Process-local allowlist. Never interpolate log arguments or exception text."""
from .runtime_settings import FACTORY
from collections import deque
import logging
import json
import os
import tempfile
import math
import re
from .runtime_settings import FIELDS, CAPACITIES
import secrets
import threading
import time

# Match constant format strings only. A camera identifier must be an integer.
MESSAGES = {
    'camera %s: worker started': ('recorder', 'Worker started'),
    'camera %s: planned worker stop (%s)': ('recorder', 'Planned worker stop'),
    'Camera %s stop deferred': ('recorder', 'Stop deferred'),
    'live camera %s started': ('HLS', 'Stream started'),
    'live camera %s stopped': ('HLS', 'Stream stopped'),
    'live start failed for camera %s: %s': ('HLS', 'Stream start failed'),
    'WebRTC camera %s (%s) failed: %s': ('WebRTC', 'Connection failed'),
    'go2rtc started (private API, WebRTC port 8555)': ('go2rtc', 'Gateway started'),
    'go2rtc stopped; restarting in 5 seconds': ('go2rtc', 'Gateway exited, retrying'),
    'rotation of the local videos failed': ('storage', 'Cleanup failed'),
    'ONVIF callback capacity reached (%d rejected since startup)': ('ONVIF', 'Callback capacity reached'),
}


LEVELS = ('DEBUG','INFO','WARN','ERROR','CRITICAL')
MODES = ('Minimum','Normal','Debug')
LABELS = {m for _,m in MESSAGES.values()} | {
    'Planned worker stop / shutdown','Planned worker stop / reconfigure',
    'online','offline','error','uploaded','motion','Camera connection','Segment length','Storage',
    'launch','stop','first_frame','backoff','exit','watchdog','disk_low','write_error',
    'frame_stall','segment_stall','timing','hole','assembly_mismatch','snapshot','launch_failed',
    'delay','worker','segment','progress','Restart'}
# Also accept old labels when restoring an existing handoff file.
LABELS.update({'Notification','Clip saved','FFmpeg starting','Stream stalled, restarting',
               'Recording paused, low space','Subscription renewed','Subscription confirmed'})
EVENTS = {
    'ONVIF': {'Notification'},
    'recorder': {'Motion detected','Motion ended','Motion resumed','Motion expired',
                 'Recording started','Rotation','Episode ended','Episode discarded'},
    'storage': {'Clip assembled','Clip saved','Clip uploaded','Publication failed','SMB operation failed',
                'Unverified MP4 sources preserved'},
}
PROPERTIES = {'ismotion':'IsMotion','motionalarm':'MotionAlarm','ispeople':'IsPeople'}
DETAIL = re.compile(
    r'(?:(?:IsMotion|IsPeople|MotionAlarm|Unknown)=(?:true|false|unknown)'
    r'|trigger=(?:IsMotion|IsPeople|MotionAlarm|Continuous|External|Unknown)'
    r'|(?:clip|segments|part)=[0-9]{1,19}'
    r'|(?:pre|post|duration|elapsed)=[0-9]{1,10}(?:[.][0-9]{1,3})?s'
    r'|size=[0-9]{1,12}(?:[.][0-9]{1,3})?MB|target=(?:local|SMB)'
    r'|reason=(?:expired|reset|clock|post_roll_elapsed|not_qualified|io|storage|'
    r'nas_auth|nas_offline|nas_full|nas_invalid|nas_encryption))')
KEYS = {f.key for f in FIELDS}


def safe_event(component, message):
    label, sep, rest = message.partition(' · ')
    return (label in EVENTS.get(component, ()) and
            (not sep or all(DETAIL.fullmatch(field) for field in rest.split(' '))))


def camera_label(name):
    # Resolve only display names at read time. Never store them in the ring.
    if (isinstance(name,str) and re.fullmatch(r'[\w .()\-]{1,64}',name)
            and not re.search(r'(?i)token|secret|password|bearer|[a-z0-9_-]{30,}',name)):
        return name.strip()
    return ''


def safe(component, message):
    return (type(component) is str and component in {'recorder','configuration','HLS','WebRTC',
            'ONVIF','storage','go2rtc','application'} and type(message) is str and len(message)<=320
            and (message in LABELS or safe_event(component,message) or component=='configuration' and set(message.split(', ')) <= KEYS))


class History(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.mode = FACTORY['log_mode']
        self.io = threading.RLock()
        self.rows = deque(maxlen=FACTORY['log_capacity'])
        self.serial = 0
        self.instance = secrets.token_hex(8)
        self.guard = threading.Lock()
        self.dropped = 0

    def handle(self, record):
        # Avoid Handler.handle's blocking I/O lock.
        if record.levelno < (30,20,10)[self.mode]:
            return
        if type(record.msg) is not str or len(record.msg) > 200:
            return
        spec = MESSAGES.get(record.msg)
        if not spec:
            return
        component, message = spec
        args = record.args
        camera = args[0] if type(args) is tuple and args and 'camera %s' in record.msg.lower() else None
        if message == 'Planned worker stop' and type(args) is tuple and len(args)==2:
            if type(args[1]) is str and args[1] in ('shutdown','reconfigure'):
                message += ' / ' + args[1]
        self.add(component, message, camera, record.levelno)

    def event(self, component, label, camera, level=logging.INFO, **fields):
        """One bounded, allowlisted summary, including on restore. No raw log arguments."""
        if level < (30,20,10)[self.mode]:
            return
        name = getattr(camera,'name',None)
        if isinstance(name,str) and re.fullmatch(r'camera-[0-9]{1,18}',name):
            camera = int(name[7:])
        details = []
        for key,value in fields.items():
            if value is None:
                continue
            if key in ('pre','post','duration','elapsed','size'):
                if type(value) not in (float,int) or not 0 <= value < 1e19:
                    continue
                value = (f'{value/1e6:.3f}MB' if key=='size' else f'{value:.3f}s')
            if type(value) not in (str,int) or (type(value) is int and not 0 <= value < 10**19):
                continue
            field = f'{key}={value}'
            if DETAIL.fullmatch(field):
                details.append(field)
        self.add(component, label + (' · ' + ' '.join(details) if details else ''), camera, level)

    def add(self, component, message, camera=None, level=logging.INFO):
        """Only fixed internal labels and validated field names may enter here."""
        if type(level) is not int or not safe(component, message):
            return
        # The instance boundary must survive log handoff even in Minimum mode.
        if level < (30,20,10)[self.mode] and (component, message) != ('application', 'Restart'):
            return
        if not self.guard.acquire(False):
            self.dropped += 1
            return
        try:
            self.serial += 1
            severity = LEVELS[min(4,level//10-1)]
            cid = camera if type(camera) is int and 0 < camera < 2**63 else None
            self.rows.append((self.serial, time.time(), severity, component[:30], cid, message[:320], self.instance))
        finally:
            self.guard.release()

    def page(self, after, filters=None, export=False):
        with self.guard:
            rows = list(self.rows)
            capacity, mode, instance, dropped = self.rows.maxlen, self.mode, self.instance, self.dropped
        f = filters or {}
        query = f.get('q','')[:100].casefold()
        matches = rows
        severity, component, camera = (f.get(k) for k in ('severity','component','camera'))
        if query or severity or component or camera:
            matches = [r for r in rows if (not severity or r[2] == severity)
                       and (not component or r[3] == component)
                       and (not camera or str(r[4]) == camera)
                       and (not query or query in f'{r[2]} {r[3]} {r[4] or ""} {r[5]}'.casefold())]
        if export:
            return matches
        visible = matches[-1000:]
        return dict(instance=instance, dropped=dropped, capacity=capacity, mode=MODES[mode],
                    count=len(rows), matching=len(matches), components=sorted({r[3] for r in rows}),
                    span=[rows[0][1],rows[-1][1]] if rows else [],
                    first=visible[0][0] if visible else 0, rows=[r for r in visible if r[0]>after])

    def configure(self, settings):
        with self.io:
            with self.guard:
                self.mode = settings.log_mode
                if settings.log_capacity in CAPACITIES and settings.log_capacity != self.rows.maxlen:
                    self.rows = deque(self.rows,maxlen=settings.log_capacity)
            if not settings.log_keep:
                self.discard(settings)

    def discard(self, settings):
        with self.io:
            (settings.data_dir/'application-v1.json').unlink(missing_ok=True)

    def clear(self, settings):
        with self.io:
            self.discard(settings)
            with self.guard:
                self.rows.clear()
                self.instance = secrets.token_hex(8)
                self.dropped = 0

    def save(self, settings, deadline=None):
        with self.io:
            if not settings.log_keep or (deadline is not None and time.monotonic() >= deadline):
                return
            tmp = None
            try:
                with self.guard:
                    rows = list(self.rows)
                with tempfile.NamedTemporaryFile(dir=settings.data_dir,delete=False) as file:
                    tmp = file.name
                    file.write(json.dumps([1,rows],separators=(',',':')).encode())
                if deadline is None or time.monotonic() < deadline:
                    os.replace(tmp,settings.data_dir/'application-v1.json')
            except OSError:
                self.dropped += 1
            finally:
                if tmp:
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass

    def restore(self, settings):
        with self.io:
            try:
                self.configure(settings)
                if not settings.log_keep:
                    return
                with (settings.data_dir/'application-v1.json').open('rb') as file:
                    if os.fstat(file.fileno()).st_size > 24000000:
                        return
                    envelope = json.loads(file.read(24000001))
                if type(envelope) is not list or len(envelope) != 2:
                    return
                version, rows = envelope
                if type(version) is not int or version != 1 or type(rows) is not list or len(rows)>50000:
                    return
                last = 0
                for serial,ts,level,component,cid,msg,pid in rows:
                    if not (type(serial) is int and last<serial<2**63 and type(ts) in (float,int)
                            and math.isfinite(ts) and 0<ts<1e11 and level in LEVELS
                            and safe(component,msg) and (cid is None or type(cid) is int and 0<cid<2**63)
                            and type(pid) is str and len(pid)==16 and all(c in '0123456789abcdef' for c in pid)):
                        return
                    last = serial
                self.discard(settings)
                with self.guard:
                    combined = rows + list(self.rows)
                    self.rows = deque(((i,*r[1:]) for i,r in enumerate(combined,1)),maxlen=self.rows.maxlen)
                    self.serial = len(combined)
            except FileNotFoundError:
                pass
            except (OSError,ValueError,TypeError,OverflowError,RecursionError):
                self.dropped += 1
            finally:
                self.add('application','Restart')


history = History()
logging.getLogger('akealens').addHandler(history)
