"""Read-only Linux measurements. Missing sources remain unknown."""
from dataclasses import dataclass
import math
import os
from pathlib import Path
import shutil
from statistics import mean
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, build_opener

from recording_buffer import MIB, benchmark_headroom, memory_constraints


PROC = Path('/proc')
SYS = Path('/sys')
CPU_THRESHOLDS = {'cpu': 92, 'container_cpu': 90, 'cpu_throttle': 12}
SYNTHETIC_CPU_THRESHOLDS = {**CPU_THRESHOLDS, 'cpu': 95, 'container_cpu': 95}
CPU_REASONS = {'cpu': 'cpu', 'container_limits': 'container_cpu', 'cpu_throttle': 'cpu_throttle'}


def read(path):
    try:
        return path.read_text().strip()
    except OSError:
        return ''


def fields(path):
    return {parts[0]: parts[1] for line in read(path).splitlines()
            if len(parts := line.split()) >= 2}


def number(value):
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


def cgroup():
    root = SYS / 'fs/cgroup'
    dir_ = next((line[3:] for line in read(PROC / 'self/cgroup').splitlines()
                 if line.startswith('0::')), '/')
    folder = root / dir_.lstrip('/')
    return folder if (folder / 'cpu.stat').exists() else root


def cpu_capacity(folder):
    """Effective CPUs for both admission and measurements, including fractional quotas."""
    try:
        affinity = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        affinity = os.cpu_count() or 1
    quotas = []
    root = SYS / 'fs/cgroup'
    for parent in (folder, *folder.parents):
        if parent != root and root not in parent.parents:
            break
        values = read(parent / 'cpu.max').split()
        if len(values) == 2 and all(v.isdigit() and int(v) > 0 for v in values):
            quotas.append(int(values[0]) / int(values[1]))
    if not quotas and not (folder / 'cpu.max').exists():
        groups = (line.split(':', 2) for line in read(PROC / 'self/cgroup').splitlines())
        location = next((row[2] for row in groups if len(row) == 3 and 'cpu' in row[1].split(',')), '/')
        for name in ('cpu', 'cpu,cpuacct', 'cpuacct,cpu'):
            legacy = root / name
            if not legacy.is_dir():
                continue
            task = legacy / location.lstrip('/')
            for parent in (task, *task.parents):
                if parent != legacy and legacy not in parent.parents:
                    break
                quota = number(read(parent / 'cpu.cfs_quota_us'))
                period = number(read(parent / 'cpu.cfs_period_us'))
                if quota and quota > 0 and period and period > 0:
                    quotas.append(quota / period)
            break
    return min(affinity, *quotas) if quotas else affinity


def pressure(path):
    line = next((line for line in read(path).splitlines() if line.startswith('full ')), '')
    if 'avg10=' in line:
        try:
            value = float(line.split('avg10=', 1)[1].split()[0])
            return value if math.isfinite(value) and 0 <= value <= 100 else None
        except (ValueError, IndexError):
            pass
    return None


class OptionalSource:
    """An absent source stays absent. A working source can recover with backoff."""
    def __init__(self, candidates, clock=time.monotonic):
        self.clock = clock
        self.reader = None
        self.scope = None
        self.next_read = 0
        self.delay = 30
        for scope, reader in candidates:
            if reader() is not None:
                self.scope, self.reader = scope, reader
                break

    def read(self):
        now = self.clock()
        if self.reader is None or now < self.next_read:
            return None
        value = self.reader()
        if value is None:
            self.next_read = now + self.delay
            self.delay = min(600, self.delay * 2)
        else:
            self.delay = 30
        return value


def sensor_readings(paths, scale=1):
    result = [number(read(path)) for path in paths]
    return [value / scale for value in result if value is not None]


class LinuxSensors:
    def __init__(self, folder=None):
        folder = folder or cgroup()
        thermal = ('cpu', 'soc', 'x86_pkg_temp', 'package')
        zones = tuple(zone / 'temp' for zone in (SYS / 'class/thermal').glob('thermal_zone*')
                      if any(word in read(zone / 'type').lower() for word in thermal))
        throttle_paths = tuple((SYS / 'devices/system/cpu').glob('cpu[0-9]*/thermal_throttle/core_throttle_count'))
        self.sources = {
            'temperature': OptionalSource([('sensor', lambda: max(
                (value for value in sensor_readings(zones, 1000) if 0 < value < 150), default=None))]),
            'throttle_count': OptionalSource([('sensor', lambda: self.total_throttles(throttle_paths))]),
        }
        for name in ('io', 'memory'):
            self.sources[name+'_pressure'] = OptionalSource([
                (scope, lambda path=path: pressure(path))
                for scope, path in (('cgroup', folder / f'{name}.pressure'), ('linux', PROC / 'pressure' / name))
            ])

    @staticmethod
    def total_throttles(paths):
        values = sensor_readings(paths)
        return int(sum(values)) if values and len(values) == len(paths) else None

    def sample(self):
        return {key: {'value': value, 'scope': source.scope} for key, source in self.sources.items()
                if (value := source.read()) is not None}


def cpu_stats():
    return {row[0]: [int(v) for v in row[1:9]] for line in read(PROC / 'stat').splitlines()
            if len(row := line.split()) >= 9 and row[0].startswith('cpu')
            and all(v.isdigit() for v in row[1:9])}


def classify_process(args, synthetic):
    name = Path(args[0]).name if args else ''
    if name == 'go2rtc':
        return 'simulator' if synthetic else 'go2rtc'
    if name.startswith('python'):
        return 'python'
    if name == 'ffprobe':
        return 'ffprobe'
    if name == 'ffmpeg':
        if '-stream_loop' in args:
            return 'simulator'
        if '-segment_format' in args:
            return 'recorder'
        if any(Path(arg).name == 'day.mp4.part' for arg in args):
            return 'export'
        if 'null' in args and synthetic and '-rtsp_transport' in args:
            return 'simulator'
        if 'concat' in args or '-xerror' in args:
            return 'archive'
    return None


class ProcessCPU:
    """Best-effort sampling of the application's process tree, without storing argv."""
    def __init__(self, root):
        self.root = root
        self.benchmark_group = os.getpgrp()
        self.groups = {}
        self.hz = os.sysconf('SC_CLK_TCK')

    def read(self):
        rows = {}
        counters = {}
        groups = {}
        for entry in PROC.iterdir():
            if not entry.name.isdigit():
                continue
            stat = read(entry / 'stat').rpartition(')')[2].split()
            if len(stat) >= 20:
                try:
                    rows[int(entry.name)] = tuple(int(stat[i]) for i in (1, 2, 11, 12, 19))
                except ValueError:
                    continue
        descendants = {self.root}
        # Resolve ancestry using the same snapshot; exit/reparent races are skipped.
        for pid, (parent, group, user, system, start) in rows.items():
            current, seen = parent, set()
            while current in rows and current not in descendants and current not in seen:
                seen.add(current)
                current = rows[current][0]
            if pid != self.root and current not in descendants:
                continue
            descendants.update(seen)
            descendants.add(pid)
            key = (pid, start)
            label = self.groups.get(key)
            if key not in self.groups:
                try:
                    args = (PROC / str(pid) / 'cmdline').read_bytes().decode(errors='replace').split('\0')
                except OSError:
                    continue
                label = classify_process(args, group == self.benchmark_group)
            groups[key] = label
            if label:
                counters[key] = (label, user + system)
        self.groups = groups
        return counters

    def usage(self, before, now, seconds, cores):
        groups = {}
        for key, (label, ticks) in now.items():
            if key in before:
                groups[label] = groups.get(label, 0) + max(0, ticks - before[key][1])
        return {label: round(ticks * 100 / self.hz / seconds / cores, 2) for label, ticks in groups.items()}

@dataclass
class Counters:
    at: float
    cpus: dict
    usage: int | None
    throttle_us: int | None
    disks: dict
    thermal: int | None
    processes: dict


class Metrics:
    def __init__(self, paths, web_port, app_pid=None):
        self.paths = paths
        self.folder = cgroup()
        self.cores = cpu_capacity(self.folder)
        self.sensors = LinuxSensors(self.folder)
        self.cpu_counter = OptionalSource([
            ('cgroup', lambda: fields(self.folder / 'cpu.stat') or None)])
        self.legacy_cpu = OptionalSource([
            ('cgroup', lambda: number(read(SYS / 'fs/cgroup/cpuacct/cpuacct.usage')))]
            if not self.cpu_counter.reader else [])
        self.system_cpu = OptionalSource([('linux', lambda: cpu_stats() or None)])
        self.disk_counter = OptionalSource([('linux', lambda: read(PROC / 'diskstats') or None)])
        self.web_port = web_port
        self.web = build_opener(ProxyHandler({}))
        self.process_cpu = ProcessCPU(app_pid) if app_pid else None
        self.reset()
        self.first_thermal = self.previous.thermal

    def reset(self):
        self.previous = self.counters()

    def counters(self):
        cpu = self.cpu_counter.read() or {}
        usage = number(cpu.get('usage_usec'))
        if usage is None:
            nanoseconds = self.legacy_cpu.read()
            usage = nanoseconds // 1000 if nanoseconds is not None else None
        disks = {}
        for line in (self.disk_counter.read() or '').splitlines():
            row = line.split()
            if len(row) >= 13:
                disks[(int(row[0]), int(row[1]))] = [int(row[i]) for i in (3, 5, 6, 7, 9, 10, 12)]
        return Counters(time.monotonic(), self.system_cpu.read() or {}, usage, number(cpu.get('throttled_usec')),
                        disks, self.sensors.sources['throttle_count'].read(), self.process_cpu.read() if self.process_cpu else {})

    def web_health(self):
        if not self.web_port:
            return None
        start = time.monotonic()
        try:
            with self.web.open(f'http://127.0.0.1:{self.web_port}/healthz', timeout=0.75) as response:
                return round((time.monotonic() - start) * 1000, 1) if response.status == 200 else 1000
        except HTTPError:
            return 1000
        except (URLError, OSError, TimeoutError):
            return 1000

    def sample(self):
        before, now = self.previous, self.counters()
        self.previous = now
        seconds = max(0.01, now.at - before.at)
        cpus = {}
        wait = None
        for key, counters in now.cpus.items():
            if key not in before.cpus:
                continue
            delta = [a-b for a,b in zip(counters, before.cpus[key])]
            total = sum(delta)
            if total > 0:
                cpus[key] = round(100 * (total - delta[3] - delta[4]) / total, 2)
                if key == 'cpu':
                    wait = round(100 * max(0, delta[4]) / total, 2)
        container = ((now.usage - before.usage) / seconds / self.cores / 10000
                     if now.usage is not None and before.usage is not None else None)
        throttle = ((now.throttle_us - before.throttle_us) / seconds / 10000
                    if now.throttle_us is not None and before.throttle_us is not None else None)
        disks = {}
        for name, path in self.paths.items():
            device = path.stat().st_dev
            key = (os.major(device), os.minor(device))
            old, new = before.disks.get(key), now.disks.get(key)
            usage = shutil.disk_usage(path)
            row = {'free_mib': round(usage.free / MIB), 'size_mib': round(usage.total / MIB),
                   'busy_pct': None, 'latency_ms': None, 'read_mib_s': None, 'write_mib_s': None}
            if old and new:
                reads, read_sectors, read_ms, writes, write_sectors, write_ms, busy_ms = (
                    max(0, a-b) for a,b in zip(new, old))
                row.update(busy_pct=min(100, round(busy_ms / seconds / 10, 1)),
                           latency_ms=round((read_ms + write_ms) / (reads + writes), 1) if reads + writes else None,
                           read_mib_s=round(read_sectors * 512 / MIB / seconds, 2),
                           write_mib_s=round(write_sectors * 512 / MIB / seconds, 2))
            disks[name] = row
        memory = memory_constraints()
        sensors = self.sensors.sample()
        process_cpu = (self.process_cpu.usage(before.processes, now.processes, seconds, self.cores)
                       if self.process_cpu else {})
        return dict(interval=now.at - before.at, process_cpu=process_cpu,
                    cpu=cpus.pop('cpu', None), cores=cpus, effective_cores=self.cores,
                    container_cpu=container, cpu_throttle=throttle, io_wait=wait, disks=disks,
                    io_pressure=sensors.get('io_pressure', {}).get('value'),
                    memory_pressure=sensors.get('memory_pressure', {}).get('value'),
                    scopes={key: row['scope'] for key, row in sensors.items()},
                    memory_reserve_breached=bool(memory and benchmark_headroom(memory)[0] < 0),
                    free_memory_mib=min((free // MIB for _, _, free in memory), default=None),
                    free_memory_pct=min((round(100 * free / total, 1) for _, total, free in memory
                                         if total > 0), default=None),
                    temperature=sensors.get('temperature', {}).get('value'), thermal_throttle=(now.thermal > self.first_thermal
                              if now.thermal is not None and self.first_thermal is not None else None),
                    web_ms=self.web_health())


def percentile(values, fraction):
    values = sorted(value for value in values if value is not None)
    return values[max(0, math.ceil(len(values)*fraction)-1)] if values else None


def summarize(samples):
    if not samples:
        return {}
    metrics = {}
    for key in ('cpu', 'container_cpu', 'cpu_throttle', 'io_wait', 'io_pressure', 'memory_pressure',
                'temperature', 'web_ms'):
        values = [s[key] for s in samples if s[key] is not None]
        metrics[key] = {'mean': round(mean(values), 2), 'p95': round(percentile(values, .95), 2)} if values else None
        if values and key in CPU_REASONS.values():
            metrics[key]['peak'] = round(max(values), 2)
    temperatures = [s['temperature'] for s in samples if s['temperature'] is not None]
    metrics['temperature_change'] = round(temperatures[-1] - temperatures[0], 2) if len(temperatures) > 1 else None
    metrics.update(effective_cores=samples[-1]['effective_cores'],
                   free_memory_mib=min((s['free_memory_mib'] for s in samples
                                        if s['free_memory_mib'] is not None), default=None),
                   free_memory_pct=min((s['free_memory_pct'] for s in samples
                                        if s['free_memory_pct'] is not None), default=None),
                   thermal_throttle=(any(s['thermal_throttle'] for s in samples)
                                     if any(s['thermal_throttle'] is not None for s in samples) else None))
    metrics['scopes'] = {key: value for sample in samples for key, value in sample.get('scopes', {}).items()}
    metrics['cores'] = {key: percentile([s['cores'].get(key) for s in samples], .95)
                        for key in sorted({key for s in samples for key in s['cores']})}
    groups = {group for sample in samples for group in sample.get('process_cpu', {})}
    # Disappearing processes and short-lived tasks may escape this estimate.
    metrics['process_cpu'] = {group: round(mean(s.get('process_cpu', {}).get(group, 0) for s in samples), 2)
                              for group in sorted(groups)}
    metrics['disks'] = {}
    for path, row in samples[-1]['disks'].items():
        metrics['disks'][path] = {**row, **{key: percentile([s['disks'][path].get(key) for s in samples], .95)
            for key in ('busy_pct', 'latency_ms', 'read_mib_s', 'write_mib_s')}}
    return metrics


def above(value, threshold):
    return value is not None and value >= threshold


def below(value, threshold):
    return value is not None and value < threshold


def emergency(sample, reserve_mib, cpu_thresholds=CPU_THRESHOLDS):
    reasons = []
    if sample.get('memory_reserve_breached') or below(sample['free_memory_mib'], 160) or above(sample['memory_pressure'], 5):
        reasons.append('memory')
    if any(row['free_mib'] < reserve_mib for row in sample['disks'].values()):
        reasons.append('storage_space')
    if above(sample['temperature'], 82) or sample['thermal_throttle']:
        reasons.append('temperature')
    reasons.extend(reason for reason, field in CPU_REASONS.items()
                   if above(sample[field], cpu_thresholds[field]))
    if above(sample['io_wait'], 25) or above(sample['io_pressure'], 20):
        reasons.append('storage_io')
    if above(sample['web_ms'], 750):
        reasons.append('web')
    return reasons


def bottlenecks(metrics, steady_samples):
    def high(key, statistic, threshold):
        return metrics.get(key) is not None and above(metrics[key][statistic], threshold)

    def sustained(key):
        values = [sample[key] for sample in steady_samples if sample[key] is not None]
        if len(values) < 6:
            return False
        # The p95 of a short run can be its single highest sample.
        return mean(values) >= 70 or (percentile(values, .95) >= 85 and
                                    sum(value >= 85 for value in values) >= 3)

    reasons = []
    if high('io_wait', 'p95', 10) or high('io_pressure', 'p95', 8) or any(
            above(row['busy_pct'], 90) and above(row['latency_ms'], 25) for row in metrics['disks'].values()):
        reasons.append('storage_io')
    if sustained('container_cpu'):
        reasons.append('container_limits')
    if sustained('cpu'):
        reasons.append('cpu')
    if high('cpu_throttle', 'mean', 3):
        reasons.append('cpu_throttle')
    if below(metrics['free_memory_pct'], 20) or high('memory_pressure', 'p95', 2):
        reasons.append('memory')
    if high('temperature', 'p95', 78) or metrics['thermal_throttle']:
        reasons.append('temperature')
    if high('web_ms', 'p95', 400):
        reasons.append('web')
    return reasons


def warnings(metrics):
    return ['busy_core'] if any(above(value, 95) for value in metrics.get('cores', {}).values()) else []


def recovery_healthy(sample, baseline, reserve_mib):
    if sample['free_memory_mib'] is None or emergency(sample, reserve_mib):
        return False
    if any(sample[key] is None and baseline.get(key) for key in ('temperature', 'web_ms', 'cpu_throttle')):
        return False
    if bottlenecks(summarize([sample]), [sample]):
        return False
    return all(sample[key] is not None and sample[key] <= min(70, baseline[key]['mean'] + 10)
               for key in ('cpu', 'container_cpu') if baseline.get(key))
