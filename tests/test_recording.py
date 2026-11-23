import json
from pathlib import Path
import socket
import struct
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from pftracker.config import DEFAULTS, validate
from pftracker.recording import Recorder, USBStorage, HEADER, msm_signal, backup_window
from pftracker.rtcm import crc24q
from pftracker.service import Service
from test_integration import until
from test_rtk import frame
from test_tracker import sentence


def msm(kind=1077, present=True, cell=True):
    # Valid CRC and MSM masks; not a synthetic position or solver input test.
    bits = f'{kind:012b}' + '0' * 61
    bits += ('1' if present else '0') + '0' * 63
    bits += ('1' if present else '0') + '0' * 31
    if present:
        bits += '1' if cell else '0'
    bits += '0' * (-len(bits) % 8)
    body = int(bits, 2).to_bytes(len(bits)//8, 'big')
    data = b'\xd3' + len(body).to_bytes(2, 'big') + body
    return data + crc24q(data).to_bytes(3, 'big')


def unpack(data):
    result = []
    offset = 0
    while offset < len(data):
        at, source, size = HEADER.unpack_from(data, offset)
        offset += HEADER.size
        result.append((at, source, data[offset:offset+size]))
        offset += size
    return result


class MemoryStorage:
    def __init__(self):
        self.data = {}
        self.fail = False

    def write(self, name, data):
        if self.fail:
            raise OSError('USB unavailable')
        self.data[name] = data


class RecordingTests(unittest.TestCase):
    def setUp(self):
        window = patch('pftracker.recording.backup_window',return_value=False)
        window.start()
        self.addCleanup(window.stop)
        self.c = {**DEFAULTS, 'debug_recording':True, 'msm_enabled':True,
                  'ntrip_username':'private-user', 'ntrip_password':'private-password'}
        self.storage = MemoryStorage()
        self.r = Recorder(self.c, self.storage)

    def test_no_signal_does_not_record_empty_msm_nmea_or_base(self):
        for t in range(20):
            self.r.record(0, msm(present=False), t)
            self.r.record(1, msm(1074), t)
            self.r.record(3, b'$GNRMC,invalid', t)
        self.assertIsNone(self.r.take())
        self.assertFalse(self.storage.data)
        self.assertEqual(msm_signal(msm(cell=False)), (107, False))

    def test_both_inputs_original_times_metadata_and_no_credentials(self):
        self.r.record(0, frame(1019), 9)
        self.r.record(1, frame(1005), 9.5)
        self.r.record(0, msm(), 10)
        self.r.record(1, msm(1074), 10.3)
        self.r.record(3, b'$GNGGA,test', 10.4)
        self.r.record(2, b'CSV', 10.5)
        batch = self.r.take()
        self.assertTrue(self.r.flush(batch))
        rows = unpack(batch[1])
        self.assertIn((10,0,msm()), rows)
        self.assertIn((10.3,1,msm(1074)), rows)
        self.assertIn((10,0,frame(1019)), rows)
        metadata = [json.loads(p) for _,s,p in rows if s == 4 and b'bootstrap' in p][0]
        self.assertEqual(metadata['bootstrap'][0]['received_monotonic'],9)
        self.assertNotIn(b'private-user',batch[1])
        self.assertNotIn(b'private-password',batch[1])
        self.assertEqual(self.r.snapshot()['files'],1)

    def test_all_constellations_empty_stale_and_disconnect_stop_capture(self):
        self.r.record(0,msm(),10)
        self.r.record(0,msm(1097),10)
        self.r.take()
        self.r.record(0,msm(present=False),11)
        self.r.record(1,msm(1074),11.2)
        self.assertIsNotNone(self.r.take(), 'Galileo still has observations')
        self.r.record(0,msm(1097,present=False),12)
        self.r.record(1,msm(1074),12.1)
        self.assertIsNone(self.r.take())
        self.r.record(0,msm(),13)
        self.r.take()
        self.r.record(1,msm(1074),19)
        self.assertIsNone(self.r.take(), 'Frozen rover cannot keep base recording')
        self.r.record(0,msm(),20)
        self.r.take()
        self.r.receiver_lost()
        self.r.record(1,msm(1074),20.1)
        self.assertIsNone(self.r.take())

    def test_disk_failure_retries_without_duplicate_and_buffer_is_bounded(self):
        self.r.record(0,msm(),10)
        batch = self.r.take()
        self.storage.fail = True
        self.assertFalse(self.r.flush(batch))
        self.assertIn('USB unavailable',self.r.snapshot()['last_error'])
        with patch('pftracker.recording.MAX_BUFFER',4096):
            for _ in range(1000):
                self.r.record(1,msm(1074),11)
        self.assertLessEqual(self.r.snapshot()['buffered_bytes'],4096+len(batch[1]))
        self.assertGreater(self.r.snapshot()['dropped_records'],0)
        self.storage.fail = False
        self.assertTrue(self.r.flush(batch))
        self.assertEqual(len(self.storage.data),1)
        info = json.loads(unpack(self.r.take()[1])[0][2])
        self.assertGreater(info['dropped_records'],0)

    def test_disabled_and_invalid_configuration(self):
        r = Recorder(DEFAULTS,self.storage)
        r.record(0,msm())
        self.assertIsNone(r.take())
        self.assertFalse(validate({})['debug_recording'])
        self.assertTrue(validate(self.c)['debug_recording'])
        for key,value in [('debug_usb_device','/conf/not-usb'),('debug_usb_device','/dev/gpt/../ada0'),
                          ('debug_record_mb',0),('debug_record_mb',8.5),('debug_record_mb',True),
                          ('debug_recording',1),('msm_enabled',False),('ntrip_password','')]:
            with self.subTest(key=key,value=value), self.assertRaises(ValueError):
                validate({**self.c,key:value})

    def test_publish_budget_reserve_and_atomic_retry(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            storage=USBStorage('/unused',8)
            storage.publish(root,'one.rtkcap',b'first')
            storage.publish(root,'one.rtkcap',b'first')
            self.assertEqual(len(list(root.iterdir())),1)
            with self.assertRaisesRegex(OSError,'collision'):
                storage.publish(root,'one.rtkcap',b'different')
            storage.max_bytes=6
            with self.assertRaisesRegex(OSError,'budget'):
                storage.publish(root,'two.rtkcap',b'second')
            storage.max_bytes=8*1024*1024
            with patch('pftracker.recording.shutil.disk_usage') as usage:
                usage.return_value.free=1024
                with self.assertRaisesRegex(OSError,'reserve'):
                    storage.publish(root,'two.rtkcap',b'second')
            self.assertEqual((root/'one.rtkcap').read_bytes(),b'first')

    def test_missing_usb_never_writes_under_mountpoint(self):
        with tempfile.TemporaryDirectory() as td, patch('pftracker.recording.exclusive'):
            storage=USBStorage('/nonexistent-pftracker-usb',8)
            storage.mountpoint=Path(td)/'unmounted'
            with self.assertRaises(OSError):
                storage.write('test.rtkcap',b'data')
            self.assertFalse(storage.mountpoint.exists())

    def test_recording_yields_before_nonwaiting_scheduled_backup(self):
        cron='23 * * * * root lockf -t 0 /var/run/vehicle-backup.lock backup.sh'
        for minute,second,expected in ((22,29,False),(22,30,True),(23,0,True),(23,59,True),(24,0,False)):
            self.assertEqual(backup_window(cron,datetime(2026,11,22,18,minute,second)),expected)
        self.assertFalse(backup_window('# '+cron,datetime(2026,11,22,18,23)))
        self.assertTrue(backup_window(cron.replace('23 *','20-30/3 18'),datetime(2026,11,22,18,23)))

    def test_other_mount_or_unverified_mount_never_receives_data(self):
        with tempfile.TemporaryDirectory() as td, patch('pftracker.recording.exclusive'), \
                patch('pftracker.recording.stat.S_ISCHR',return_value=True):
            device=Path(td)/'device';device.touch()
            storage=USBStorage(str(device),8)
            storage.mountpoint=Path(td)/'mountpoint'
            with patch.object(storage,'command',return_value='msdosfs'), \
                    patch.object(storage,'matches_device',return_value=True), \
                    patch.object(storage,'mounts',return_value=[[str(device),'/mnt/backup','msdosfs']]):
                with self.assertRaisesRegex(OSError,'already mounted'):
                    storage.write('test.rtkcap',b'data')
                self.assertFalse(storage.mountpoint.exists())
            with patch.object(storage,'command',return_value='msdosfs') as command, \
                    patch.object(storage,'mounts',return_value=[]):
                with self.assertRaisesRegex(OSError,'verification failed'):
                    storage.write('test.rtkcap',b'data')
                self.assertFalse((storage.mountpoint/'pftracker-debug').exists())
                command.assert_any_call('/sbin/umount',str(storage.mountpoint))

    def test_gga_only_service_records_both_inputs_then_stops_without_signal(self):
        listener=socket.socket();listener.bind(('127.0.0.1',0));listener.listen(1)
        halt=threading.Event();controls={'signal':True};errors=[]
        def caster():
            try:
                listener.settimeout(5)
                sock,_=listener.accept()
                with sock:
                    sock.settimeout(5);request=b''
                    while b'\r\n\r\n' not in request:request+=sock.recv(4096)
                    sock.sendall(b'ICY 200 OK\r\n'+frame(1005))
                    while not halt.wait(.1):sock.sendall(msm(1074))
            except OSError as error:
                if not halt.is_set():errors.append(error)
        server=threading.Thread(target=caster);server.start()
        class USB:
            name='synthetic-loopback-only'
            def __init__(self,*_):pass
            def write(self,_):pass
            def close(self):pass
            def read(self):
                time.sleep(.05)
                utc=datetime.now(timezone.utc);t=utc.strftime('%H%M%S')
                good=controls['signal']
                return msm(present=good)+sentence(f'GNGGA,{t},4000,N,11600,E,{1 if good else 0},12,.8,40,M,0,M,,')+sentence(f'GNRMC,{t},{"A" if good else "V"},4000,N,11600,E,0,0,{utc:%d%m%y},,,A')
        with tempfile.TemporaryDirectory() as td, patch('pftracker.service.CH340',USB), \
                patch('pftracker.recording.USBStorage',return_value=self.storage), \
                patch('pftracker.recording.FLUSH_SECONDS',.05):
            c={**self.c,'queue_dir':td,'traccar_enabled':False,'rtk_enabled':False,
               'ntrip_host':'127.0.0.1','ntrip_port':listener.getsockname()[1], 'log_positions':False}
            service=Service(c,str(Path(td)/'status.json'))
            worker=threading.Thread(target=service.run);worker.start()
            try:
                until(lambda:service.recording.snapshot()['records']['1']>0,5)
                self.assertIsNone(service.rtk)
                self.assertGreater(service.recording.snapshot()['records']['0'],0)
                controls['signal']=False
                until(lambda:not service.recording.snapshot()['signal'],3)
                time.sleep(.3)
                count=service.recording.snapshot()['files']
                time.sleep(.3)
                self.assertEqual(service.recording.snapshot()['files'],count)
            finally:
                halt.set();service.stop.set();worker.join(8)
                listener.close();server.join(5)
            self.assertFalse(worker.is_alive())
            self.assertFalse(errors)
