"""No-fix reports contain telemetry, never invented or recycled coordinates."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from pftracker.config import DEFAULTS
from pftracker.nmea import Sampler
from pftracker.queue import Outbox
from pftracker.service import Service, make_payload
from test_integration import until


FIX = dict(epoch=1795300000, lat=40., lon=116., sat=12, quality=1,
           hdop=.8, speed=0., bearing=90., altitude=50.)


class TelemetryTests(unittest.TestCase):
    def test_no_fix_payload_omits_location_and_keeps_available_telemetry(self):
        diagnostics = dict(gga=dict(valid=False, fix=FIX, fix_age=60),
            rtk=dict(state='float', solution_age=30, msm_age=20,
                     solution=dict(epoch=FIX['epoch'], lat=41., lon=117., sat=5,
                                   status=2, sigma_horizontal=8., age=12., ratio=1.1),
                     ntrip=dict(state='retry', password='private', last_error='private-error')),
            rtcm=dict(valid_frames=25, bad_crc=1), fallback_reason='RTK corrections stale')
        with patch('pftracker.service.time.time', return_value=1795300060.25):
            p = make_payload(None, DEFAULTS, True, 47.14, diagnostics)
        self.assertEqual(p['timestamp'], 1795300060.25)
        self.assertEqual(p['status'], 'NO_FIX')
        self.assertEqual(p['valid'], 'false')
        self.assertEqual(p['positionSource'], 'none')
        self.assertEqual(p['rtkUsed'], 'false')
        self.assertEqual(p['fixQuality'], 0)
        self.assertEqual(p['telemetryOnly'], 'true')
        self.assertEqual(p['timestampSource'], 'system')
        self.assertTrue(p['telemetryTime'].endswith('.250Z'))
        self.assertEqual(p['deviceTemp'], 47.1)
        self.assertEqual(p['ggaValid'], 'false')
        self.assertEqual(p['ntripState'], 'retry')
        self.assertEqual(p['rtkSigmaH'], 8.)
        self.assertEqual(p['rtkSolutionFresh'], 'false')
        for field in ('lat', 'lon', 'speed', 'bearing', 'altitude', 'accuracy', 'hdop', 'motion', 'sat'):
            self.assertNotIn(field, p)
        self.assertNotIn('private', json.dumps(p))
        for temp in (None, float('nan'), float('inf')):
            self.assertNotIn('deviceTemp', make_payload(None, DEFAULTS, False, temp))

    def test_stopped_cadence_and_immediate_position_recovery(self):
        service = Service.__new__(Service)
        service.c = {**DEFAULTS, 'stopped_interval':20, 'moving_interval':1, 'move_delay':0}
        service.last_traccar_sample = None
        service.capture = Mock()
        sampler = Sampler(service.c)
        invalid = dict(valid=False, fix=FIX)  # Last known fix must not be resent.
        for now in (100, 101, 119):
            service.sample_traccar(invalid, sampler, now, {})
        self.assertEqual(service.capture.call_count, 1)
        self.assertIsNone(service.capture.call_args.args[0])
        service.sample_traccar(invalid, sampler, 120, {})
        self.assertEqual(service.capture.call_count, 2)
        valid = dict(valid=True, fix={**FIX, 'speed':10.})
        service.sample_traccar(valid, sampler, 121, {})
        self.assertEqual(service.capture.call_count, 3)
        self.assertEqual(service.capture.call_args.args[0], valid['fix'])
        for now in (122, 123, 140):
            service.sample_traccar(invalid, sampler, now, {})
        self.assertEqual(service.capture.call_count, 3)  # Loss while moving uses stopped interval.
        service.sample_traccar(invalid, sampler, 141, {})
        self.assertEqual(service.capture.call_count, 4)
        valid['fix'] = {**FIX, 'epoch':FIX['epoch']+1}
        service.sample_traccar(valid, sampler, 142, {})
        self.assertEqual(service.capture.call_count, 5)
        service.sample_traccar(valid, sampler, 143, {})
        self.assertEqual(service.capture.call_count, 5)  # No extra telemetry while position is valid.
        service.c['traccar_enabled'] = False
        service.sample_traccar(invalid, sampler, 200, {})
        self.assertEqual(service.capture.call_count, 5)

    def test_queue_separates_system_and_gnss_clocks_across_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'outbox.sqlite'
            with patch('pftracker.service.time.time', return_value=FIX['epoch']+86400):
                telemetry = make_payload(None, DEFAULTS, False, 47.1)
            q = Outbox(path)
            self.assertTrue(q.enqueue(telemetry, 'http://127.0.0.1'))
            q.close()
            q = Outbox(path)
            try:
                position = make_payload(FIX, DEFAULTS, False)
                self.assertTrue(q.enqueue(position, 'http://127.0.0.1'))
                self.assertFalse(q.enqueue(position, 'http://127.0.0.1'))
                seq, body, _ = q.next(100)
                self.assertEqual(body['payload']['telemetryOnly'], 'false')
                q.acknowledge(seq)
                seq, body, _ = q.next(101)
                self.assertEqual(body['payload'], telemetry)
                q.acknowledge(seq)
                later = {**position, 'timestamp':telemetry['timestamp']+86400}
                self.assertTrue(q.enqueue(later, 'http://127.0.0.1'))
                self.assertTrue(q.enqueue({**telemetry, 'timestamp':FIX['epoch']-86400}, 'http://127.0.0.1'))
            finally:
                q.close()

    def test_cold_start_without_receiver_reports_temperature(self):
        with tempfile.TemporaryDirectory() as directory:
            config = {**DEFAULTS, 'enabled':True, 'queue_dir':directory, 'device_id':'LOCAL-TEST',
                      'server_url':'http://127.0.0.1', 'stopped_interval':.3,
                      'reserve_mb':16, 'log_positions':False}
            service = Service(config, str(Path(directory)/'status.json'))
            sent = []
            def receive(item, timeout):
                sent.append(item['payload'])
                return 200
            with patch('pftracker.service.CH340', side_effect=OSError('receiver absent')), \
                 patch('pftracker.service.read_temperature', return_value=(48.2, 'CPU')), \
                 patch('pftracker.service.post', side_effect=receive):
                worker = threading.Thread(target=service.run)
                worker.start()
                try:
                    until(lambda:len(sent)>=2)
                    self.assertTrue(all(p['status']=='NO_FIX' and 'lat' not in p for p in sent))
                    self.assertEqual(sent[-1]['deviceTemp'], 48.2)
                    self.assertGreaterEqual(sent[1]['timestamp']-sent[0]['timestamp'], .3)
                    self.assertEqual(service.aprs_outbox.stats()['count'], 0)
                finally:
                    service.stop.set()
                    worker.join(5)
                    self.assertFalse(worker.is_alive())
