"""Bounded, asynchronous dual-input recordings on an optional FAT USB volume.

Records use !dBI (monotonic seconds, source, payload length), then payload.
0=rover RTCM, 1=base RTCM, 2=solver CSV, 3=NMEA, 4=metadata, 5=diagnostics.
Only CRC-checked RTCM from the existing readers enters this module.
"""
from collections import OrderedDict, deque
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
import fcntl
import json
import os
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import threading
import time
import uuid

from . import __version__

HEADER = struct.Struct('!dBI')
MAX_BUFFER = 4 * 1024 * 1024
FLUSH_SECONDS = 10
SIGNAL_TIMEOUT = 5
RESERVE_BYTES = 32 * 1024 * 1024
SAFE_SETTINGS = ('baud', 'msm_mode', 'rtk_enabled', 'rtk_allow_float', 'rtk_max_age',
                 'rtk_max_sigma', 'rtk_max_gga_distance', 'fix_timeout', 'min_sat',
                 'max_hdop', 'ntrip_host', 'ntrip_port', 'ntrip_mountpoint')


def msm_signal(frame):
    """Return (constellation, has observation cells), or None for non-MSM."""
    kind = (frame[3] << 4) | (frame[4] >> 4)
    if not (1071 <= kind <= 1127 and kind % 10 in (4, 5, 6, 7)):
        return None
    bits = ''.join(f'{b:08b}' for b in frame[3:-3])
    if len(bits) < 169:
        return kind // 10, False
    cells = bits[73:137].count('1') * bits[137:169].count('1')
    return kind // 10, bool(cells and len(bits) >= 169 + cells and '1' in bits[169:169+cells])


def backup_window(crontab, now):
    """Yield around the existing non-waiting backup job's scheduled minute.

    Match minute/hour, conservatively also yielding on unscheduled weekdays.
    Thirty seconds of lead time avoids starting a mount just before cron.
    """
    def matches(field, value, maximum):
        for item in field.split(','):
            span, _, step = item.partition('/')
            step = int(step or '1')
            if span == '*':
                low, high = 0, maximum
            elif '-' in span:
                low, high = map(int, span.split('-', 1))
            else:
                low = high = int(span)
            if step > 0 and low <= value <= high and (value-low) % step == 0:
                return True
        return False
    for line in crontab.splitlines():
        fields = line.split()
        if line.lstrip().startswith('#') or len(fields) < 7 or '/var/run/vehicle-backup.lock' not in line:
            continue
        try:
            for at in (now, now + timedelta(seconds=30)):
                if matches(fields[0], at.minute, 59) and matches(fields[1], at.hour, 23):
                    return True
        except ValueError:
            continue
    return False


@contextmanager
def exclusive(path):
    """Cooperate with FreeBSD lockf, including its default unlink on exit."""
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.fstat(fd).st_ino != os.stat(path).st_ino:
            raise OSError('USB lock changed; retrying')
        yield
    finally:
        os.close(fd)


class USBStorage:
    """Mount only for bounded flushes; never use the underlying system directory."""
    mountpoint = Path('/mnt/traccar-debug')

    def __init__(self, device, max_mb):
        self.device, self.max_bytes = device, max_mb * 1024 * 1024

    @staticmethod
    def command(*args):
        return subprocess.check_output(args, stderr=subprocess.PIPE, timeout=8, text=True)

    def mounts(self):
        return [line.split() for line in self.command('/sbin/mount', '-p').splitlines()]

    def matches_device(self, source):
        try:
            return os.stat(source).st_rdev == os.stat(self.device).st_rdev
        except OSError:
            return False

    def write(self, name, data):
        try:
            schedule = Path('/etc/crontab').read_text()
        except OSError:
            schedule = ''
        if backup_window(schedule, datetime.now()):
            raise BlockingIOError('USB reserved for scheduled backup; recording buffered')
        # This second lock is also used by the existing optional vehicle USB
        # backup job. Release between flushes so backups keep their schedule.
        with exclusive('/var/run/traccar-debug-usb.lock'), exclusive('/var/run/vehicle-backup.lock'):
            if not stat.S_ISCHR(os.stat(self.device).st_mode):
                raise OSError('USB device unavailable')
            if self.command('/usr/sbin/fstyp', self.device).strip() != 'msdosfs':
                raise OSError('Debug recording requires a FAT USB partition')
            if self.mountpoint.is_symlink():
                raise OSError('Unsafe recording mountpoint')
            for row in self.mounts():
                # Recover our own verified mount after an interrupted flush.
                # Never adopt or unmount another application's mountpoint.
                if len(row) >= 3 and row[1] == str(self.mountpoint) and row[2] == 'msdosfs' and self.matches_device(row[0]):
                    self.command('/sbin/umount', str(self.mountpoint))
                    continue
                if len(row) >= 3 and (row[1] == str(self.mountpoint) or self.matches_device(row[0])):
                    raise OSError('USB already mounted; waiting for exclusive access')
            self.mountpoint.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.command('/sbin/mount_msdosfs', '-o', 'noatime', '-o', 'nosuid', '-o', 'noexec',
                         '-m', '700', '-M', '700', self.device, str(self.mountpoint))
            try:
                if not any(len(r) >= 3 and r[1] == str(self.mountpoint) and r[2] == 'msdosfs'
                           and self.matches_device(r[0]) for r in self.mounts()):
                    raise OSError('USB mount verification failed')
                folder = self.mountpoint / 'pftracker-debug'
                folder.mkdir(mode=0o700, exist_ok=True)
                if folder.is_symlink():
                    raise OSError('Unsafe recording directory')
                self.publish(folder, name, data)
            finally:
                self.command('/sbin/umount', str(self.mountpoint))

    def publish(self, folder, name, data):
        """Atomic chunk publication; retry after failed unmount is idempotent."""
        path = folder / name
        if path.exists():
            if path.read_bytes() == data:
                return
            raise OSError('Recording name collision')
        temporary = path.with_suffix('.partial')
        used = sum(p.stat().st_size for p in folder.iterdir() if p.is_file() and p != temporary)
        if used + len(data) > self.max_bytes:
            raise OSError('Recording budget reached; copy and remove old recordings')
        if shutil.disk_usage(folder).free < RESERVE_BYTES + len(data):
            raise OSError('USB free space below 32 MiB reserve')
        with open(temporary, 'wb') as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)


class Recorder:
    def __init__(self, config, storage=None):
        self.c = config
        self.enabled = config['debug_recording']
        self.storage = storage or USBStorage(config['debug_usb_device'], config['debug_record_mb'])
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.worker = threading.Thread(target=self.run, daemon=True)
        self.frames = deque()
        self.buffer_bytes = 0
        self.pending_bytes = 0
        self.signals = {}
        self.cache = OrderedDict()
        self.session = None
        self.sessions = self.sequence = self.dropped = self.written = self.files = 0
        self.counts = {str(i): 0 for i in range(6)}
        self.last_error = self.last_file = ''
        self.last_write = None
        self.solver_config = ''
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        self.prefix = f'capture-{stamp}-{uuid.uuid4().hex[:12]}'

    def start(self):
        if self.enabled:
            self.worker.start()

    def active(self, now):
        return any(now - at <= SIGNAL_TIMEOUT for at in self.signals.values())

    def add(self, source, data, now):
        if len(data) > 16384:
            self.dropped += 1
            return
        record = HEADER.pack(now, source, len(data)) + data
        if self.buffer_bytes + len(record) > MAX_BUFFER:
            self.dropped += 1
            return
        self.frames.append(record)
        self.buffer_bytes += len(record)

    def begin(self, now):
        self.sessions += 1
        self.session = self.sessions
        cached = [(source, at, frame) for (source, frame), at in self.cache.items()
                  if now - at <= 7200]
        meta = dict(format='pftracker-rtkcap-v1', version=__version__,
                    session=self.session, monotonic=now, utc=time.time(),
                    settings={k: self.c[k] for k in SAFE_SETTINGS}, solver_config=self.solver_config,
                    bootstrap=[dict(source=s, received_monotonic=t, bytes=len(f)) for s,t,f in cached])
        self.add(4, json.dumps(meta, separators=(',', ':')).encode(), now)
        # Only non-observation RTCM is seeded. Original reception times are
        # retained in metadata; replay inputs are seeded at session start.
        for source, _, frame in cached:
            self.add(source, frame, now)

    def record(self, source, data, now=None):
        if not self.enabled:
            return
        now = time.monotonic() if now is None else now
        with self.lock:
            if source in (0, 1):
                signal = msm_signal(data)
                if signal is None:
                    key = (source, data)
                    self.cache[key] = now
                    self.cache.move_to_end(key)
                    while len(self.cache) > 128:
                        self.cache.popitem(last=False)
                if source == 0 and signal is not None:
                    if not self.active(now):
                        self.session = None
                    system, present = signal
                    if present:
                        self.signals[system] = now
                    else:
                        self.signals.pop(system, None)
            if not self.active(now):
                self.session = None
                return
            if self.session is None:
                self.begin(now)
            self.add(source, data, now)

    def receiver_lost(self):
        with self.lock:
            self.signals.clear()
            self.cache.clear()
            self.session = None

    def snapshot(self):
        with self.lock:
            signal = self.active(time.monotonic())
            state = ('disabled' if not self.enabled else 'storage_error' if self.last_error else
                     'recording' if signal and self.last_write is not None else
                     'buffering' if signal else 'waiting_signal')
            return dict(enabled=self.enabled, state=state, signal=signal,
                        last_error=self.last_error, buffered_bytes=self.buffer_bytes+self.pending_bytes,
                        written_bytes=self.written, files=self.files, dropped_records=self.dropped,
                        records=dict(self.counts), last_file=self.last_file, last_write=self.last_write,
                        device=self.c['debug_usb_device'], directory='pftracker-debug',
                        max_mb=self.c['debug_record_mb'])

    def take(self):
        with self.lock:
            if not self.frames:
                return None
            self.sequence += 1
            name = f'{self.prefix}-{self.sequence:06d}.rtkcap'
            # Every chunk carries counters, so interrupted recordings are not
            # silently presented as lossless. No settings or request headers.
            info = json.dumps(dict(chunk=self.sequence, dropped_records=self.dropped), separators=(',', ':')).encode()
            at = HEADER.unpack_from(self.frames[0])[0]
            data = HEADER.pack(at, 4, len(info)) + info + b''.join(self.frames)
            self.frames.clear()
            self.buffer_bytes = 0
            self.pending_bytes = len(data)
            return name, data

    def flush(self, pending):
        name, data = pending
        try:
            self.storage.write(name, data)
        except (OSError, subprocess.SubprocessError) as error:
            with self.lock:
                # Only storage commands run here; their stderr contains no
                # NTRIP requests or credentials. Surface actionable FAT errors.
                detail = error.stderr if isinstance(error, subprocess.CalledProcessError) else None
                self.last_error = (detail.strip()[:300] if isinstance(detail,str) and detail.strip() else
                                   str(error) if isinstance(error,OSError) else 'USB mount/write command failed or timed out')
            return False
        counts = {str(i): 0 for i in range(6)}
        offset = 0
        while offset < len(data):
            _, source, size = HEADER.unpack_from(data, offset)
            counts[str(source)] += 1
            offset += HEADER.size + size
        with self.lock:
            self.written += len(data)
            self.pending_bytes = 0
            self.files += 1
            self.last_file, self.last_error, self.last_write = name, '', time.time()
            for source, count in counts.items():
                self.counts[source] += count
        return True

    def run(self):
        pending = None
        while not self.stop.wait(FLUSH_SECONDS):
            pending = pending or self.take()
            if pending and self.flush(pending):
                pending = None
        # A final bounded flush preserves the last observations on clean stop.
        if pending is None or self.flush(pending):
            pending = self.take()
            if pending:
                self.flush(pending)

    def close(self):
        self.stop.set()
        if self.worker.is_alive():
            self.worker.join(timeout=12)
