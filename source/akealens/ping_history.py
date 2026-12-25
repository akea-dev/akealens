"""Optional Linux ICMP datagrams. No raw sockets or recorder control path."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
import ipaddress
import os
import socket
import sqlite3
import threading
import time

WINDOW = 120
DAY = 86400


def echo(host):
    """Return milliseconds, False for a sent probe without reply, None if skipped."""
    try:
        ipv6 = ipaddress.ip_address(host).version == 6
        family, protocol, request, reply = ((socket.AF_INET6, socket.IPPROTO_ICMPV6, 128, 129)
                                             if ipv6 else (socket.AF_INET, socket.IPPROTO_ICMP, 8, 0))
        # Linux ping sockets supply the identifier and checksum.
        with socket.socket(family, socket.SOCK_DGRAM, protocol) as sock:
            sock.settimeout(.65)
            sock.connect((host, 0))
            nonce = os.urandom(8)
            start = time.monotonic()
            sock.send(bytes([request]) + bytes(7) + nonce)
            try:
                data = sock.recv(128)
            except PermissionError:
                return None
            except OSError:
                return False
            if data[:2] == bytes([reply, 0]) and data[8:] == nonce:
                return (time.monotonic() - start) * 1000
            return False
    except (OSError, ValueError):
        return None


@dataclass
class Samples:
    attempts: int = 0
    replies: int = 0
    total: float = 0

    def add(self, value):
        if value is None:
            return
        self.attempts += 1
        if value is not False:
            self.replies += 1
            self.total += value

    @property
    def mean(self):
        return self.total / self.replies if self.replies else None


class PingHistory:
    def __init__(self, settings):
        self.settings = settings
        self.start_lock = threading.Lock()
        self.thread = None
        self.path = settings.data_dir / 'ping-history.sqlite3'
        self.status = {}
        self.samples = {}
        self.storage_ok = True

    @property
    def enabled(self):
        return self.settings.ping_history

    def save(self, now):
        # Independent, disposable storage. Never queue or retry a busy batch.
        ready = [key for key in self.samples if key[0] + WINDOW <= now]
        rows = []
        for at, cid in ready:
            sample = self.samples.pop((at, cid))
            if sample.attempts:
                rows.append((cid, at, sample.attempts, sample.replies, sample.mean))
        try:
            if not rows and not self.path.exists():
                return
            with closing(sqlite3.connect(self.path, timeout=0)) as db, db:
                db.execute("""CREATE TABLE IF NOT EXISTS history(
                    camera INTEGER, at INTEGER, attempts INTEGER, replies INTEGER, mean REAL,
                    PRIMARY KEY(camera, at)) WITHOUT ROWID""")
                db.execute('DELETE FROM history WHERE at<? OR at>=?', (now-DAY, now))
                db.executemany('INSERT OR IGNORE INTO history VALUES(?,?,?,?,?)', rows)
            self.storage_ok = True
        except (sqlite3.Error, OSError):
            self.storage_ok = False

    def read(self, cid, start, end):
        try:
            if not self.path.is_file():
                return []
            with closing(sqlite3.connect(self.path, timeout=0)) as db:
                db.row_factory = sqlite3.Row
                return db.execute("""SELECT * FROM history WHERE camera=? AND at>=? AND at<?
                                     ORDER BY at DESC LIMIT 720""", (cid,start,end)).fetchall()
        except (sqlite3.Error, OSError):
            return []

    def view(self, cid, hours=0):
        now = int(time.time())
        status, seen = self.status.get(cid, ('ping_empty', 0))
        if not 0 <= now-seen <= 15:
            status = 'ping_empty'
        if not self.enabled:
            status = 'Deaktiviert'
        end = now // WINDOW * WINDOW - hours * 3600
        rows = self.read(cid, end-3600, end)
        by_time = {row['at']: row for row in rows}
        return dict(status=status, storage=self.storage_ok, hours=hours,
                    windows=[(at,by_time.get(at)) for at in range(end-WINDOW,end-3601,-WINDOW)]
                    if self.enabled or rows or self.path.is_file() else [])

    def context(self, cards):
        """Only describe overlapping buckets on a path with observed replies."""
        if not self.enabled:
            return
        end = int(time.time()) // WINDOW * WINDOW
        history = {}
        for card in cards:
            cid = card['camera']
            spans = card.get('spans', ())
            if not any(b > end-DAY and a < end for a,b,_ in spans):
                continue
            if cid not in history:
                rows = self.read(cid, end-DAY, end)
                history[cid] = [r for r in rows if r['attempts']-r['replies'] >= 2] if any(
                    r['replies'] for r in rows) else []
            for row in history[cid]:
                if any(a < row['at']+WINDOW and b > row['at'] for a,b,_ in spans):
                    card['ping_at'] = row['at']
                    break

    def record(self, cid, at, value):
        if value is not None:
            self.samples.setdefault((at//WINDOW*WINDOW,cid), Samples()).add(value)
        self.status[cid] = ('ping_unavailable' if value is None else
                            'ping_unconfirmed' if value is False else 'ping_reply', at)

    def start(self, supervisor):
        with self.start_lock:
            if self.thread is None:
                self.thread = threading.Thread(target=self.run, args=(supervisor,), daemon=True, name='ping-history')
                self.thread.start()

    def run(self, supervisor):
        stop = supervisor._stop
        previous = int(time.time()) // WINDOW
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix='echo') as pool:
            while not stop.is_set():
                if not self.enabled:
                    self.status.clear()
                    if self.samples and int(time.time()) // WINDOW != previous:
                        self.save(int(time.time()) // WINDOW * WINDOW)
                        previous = int(time.time()) // WINDOW
                    stop.wait(1)
                    continue
                start = time.monotonic()
                # The workers already own validated numeric camera addresses.
                targets = [(cid, entry['worker']) for cid,entry in supervisor.running.copy().items()]
                active = {cid for cid,_ in targets}
                for cid in self.status.keys() - active:
                    self.status.pop(cid, None)
                pending = []
                for i, (cid, worker) in enumerate(targets):
                    if stop.wait(max(0, start + i * 5 / len(targets) - time.monotonic())):
                        return
                    if not self.enabled:
                        break
                    if worker.stop_event.is_set() or not worker.alive:
                        continue
                    if sum(not job.done() for _,_,job in pending) < 4:
                        pending.append((cid, int(time.time()), pool.submit(echo, worker.ctx.host)))
                for cid, at, job in pending:
                    self.record(cid, at, job.result())
                now = int(time.time()) // WINDOW
                if now < previous:
                    self.samples.clear()
                if now != previous:
                    self.save(now * WINDOW)
                    previous = now
                stop.wait(max(0, start + 5 - time.monotonic()))
