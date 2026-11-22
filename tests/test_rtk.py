import socket
import threading
import time
import unittest
from unittest.mock import patch

from pftracker.config import DEFAULTS,validate
from pftracker.rtcm import MixedStream,crc24q,sentence
from pftracker.ntrip import Chunked,response,Ntrip
from pftracker.rtk import parse_solution,select_position,position_gga,position_consistency,RTK
from pftracker.nmea import NMEA,Sampler,coordinate,tod


def frame(kind,body=b''):
    payload=bytes([kind>>4,(kind&15)<<4])+body
    head=b'\xd3'+len(payload).to_bytes(2,'big')+payload
    return head+crc24q(head).to_bytes(3,'big')


class FramingTests(unittest.TestCase):
    def test_crc_known_check_value(self):
        self.assertEqual(crc24q(b'123456789'),0xCDE703)

    def test_binary_containing_nmea_and_every_fragment_boundary(self):
        binary=frame(1019,b'\n$GNGGA,garbage*00\n\xd3\x00')
        ascii_line=sentence('GNRMC,120000,V,,,,,,,181126,,,N')
        stream=ascii_line+binary+ascii_line
        for boundary in range(len(stream)+1):
            p=MixedStream()
            messages=p.feed(stream[:boundary],1)+p.feed(stream[boundary:],2)
            self.assertEqual(messages,[('nmea',ascii_line),('rtcm',binary),('nmea',ascii_line)])
            self.assertEqual(p.frames,1)

    def test_corruption_recovers_and_memory_bounded(self):
        p=MixedStream()
        good=frame(1042,b'abcd')
        bad=bytearray(good);bad[-1]^=1
        self.assertEqual(p.feed(bytes(bad)+good),[('rtcm',good)])
        self.assertEqual(p.bad_crc,1)
        p.feed(b'$'+b'x'*10000)
        self.assertLessEqual(len(p.buffer),512)


class NtripTests(unittest.TestCase):
    def test_loopback_stream_and_disconnect_invalidates_corrections(self):
        listener=socket.socket();listener.bind(('127.0.0.1',0));listener.listen(1)
        stop=threading.Event();release=threading.Event();received=[];requests=[];errors=[]
        def caster():
            try:
                listener.settimeout(5)
                sock,_=listener.accept()
                with sock:
                    sock.settimeout(5);request=b''
                    while b'\r\n\r\n' not in request:request+=sock.recv(4096)
                    requests.append(request)
                    sock.sendall(b'ICY 200 OK\r\n'+frame(1005)+frame(1074))
                    release.wait(5)
            except OSError as error:errors.append(error)
        server=threading.Thread(target=caster);server.start()
        client=Ntrip({**DEFAULTS,'ntrip_host':'127.0.0.1','ntrip_port':listener.getsockname()[1],
                      'ntrip_username':'test','ntrip_password':'test-only'},stop,received.append)
        client.set_gga(sentence('GNGGA,120000,4000,N,11600,E,1,10,1,50,M,-6,M,,').decode().strip())
        def consume():
            try:client.stream('AUTO')
            except OSError:pass
        worker=threading.Thread(target=consume);worker.start()
        try:
            until=time.monotonic()+4
            while len(received)<2 and time.monotonic()<until:time.sleep(.01)
            self.assertEqual(len(received),2)
            self.assertIsNotNone(client.snapshot()['correction_age'])
            self.assertIn(b'Ntrip-GGA: $GPGGA',requests[0])
            self.assertNotIn('test-only',str(client.snapshot()))
            release.set();worker.join(3)
            self.assertFalse(worker.is_alive())
            self.assertIsNone(client.snapshot()['correction_age'])
        finally:
            stop.set();release.set();client.close();worker.join(3);server.join(3);listener.close()
        self.assertFalse(errors)

    def test_icy_and_http_and_secret_safe_errors(self):
        for data,expected in [(b'ICY 200 OK\r\n'+frame(1005),False),
                              (b'HTTP/1.1 200 OK\r\nContent-Type: gnss/data\r\nTransfer-Encoding: chunked\r\n\r\n',True)]:
            a,b=socket.socketpair()
            try:
                a.sendall(data)
                body,chunked=response(b)
                self.assertEqual(chunked,expected)
                if not chunked:self.assertEqual(body,frame(1005))
            finally:a.close();b.close()
        a,b=socket.socketpair()
        try:
            a.sendall(b'HTTP/1.1 401 secret-password-reflection\r\n\r\n')
            with self.assertRaisesRegex(OSError,'^NTRIP HTTP 401$'):response(b)
        finally:a.close();b.close()

    def test_chunked_fragmentation(self):
        p=Chunked();data=b'3\r\nabc\r\n2;foo=bar\r\nde\r\n'
        result=b''.join(p.feed(bytes([x])) for x in data)
        self.assertEqual(result,b'abcde')
        with self.assertRaisesRegex(ValueError,'^Invalid NTRIP chunk size$'):
            Chunked().feed(b'secret-reflection\r\n')


class NtripRtkTests(unittest.TestCase):
    def setUp(self):
        clock = patch('time.monotonic', return_value=100.)
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        self.raw = sentence('GNGGA,120000,4000,N,11600,E,1,12,0.8,50,M,-6,M,,')
        parser = NMEA()
        parser.feed(self.raw + sentence('GNRMC,120000,A,4000,N,11600,E,0,0,181126,,,A'), 100)
        self.gps = parser.snapshot(100)
        self.rtk = RTK(DEFAULTS.copy(), threading.Event())
        self.rtk.ntrip.set_gga(self.raw.decode().strip(), self.gps)
        self.sol = dict(epoch=self.gps['fix']['epoch'], lat=40.0001, lon=116.0001,
                        ellipsoid_height=44, status=1, sat=10, sigma_horizontal=.02,
                        sigma_up=.04, age=.5, ratio=5)
        self.rtk.solution = self.sol.copy()
        self.rtk.solution_at = self.rtk.last_msm = self.rtk.ntrip.last_frame = 100.

    def fields(self):
        line = self.rtk.ntrip.get_gga()
        body = line.decode().strip()[1:].split('*')[0]
        self.assertEqual(line, sentence(body))
        self.assertTrue(line.startswith(b'$GPGGA,'))
        return body.split(',')

    def test_fix_float_and_fallback_follow_current_solver(self):
        f = self.fields()
        self.assertEqual(f[1], '120000.000')
        self.assertAlmostEqual(coordinate(f[2], f[3], True), self.sol['lat'], places=8)
        self.assertAlmostEqual(coordinate(f[4], f[5], False), self.sol['lon'], places=8)
        self.assertEqual(f[6:14], ['4', '12', '0.80', '50.000', 'M', '-6.000', 'M', '0.5'])
        self.rtk.solution = {**self.sol, 'status':2}
        self.assertEqual(self.fields()[6], '5')
        self.rtk.c['rtk_allow_float'] = False
        self.assertEqual(self.fields()[6], '1')
        self.rtk.solution = None
        self.assertEqual(self.fields()[6], '1')
        self.assertEqual(self.gps['fix']['quality'], 1)

    def test_satellites_come_from_original_sentence_for_fix_and_float(self):
        for status, quality in ((1, '4'), (2, '5')):
            self.rtk.solution = {**self.sol, 'status':status}
            for satellites in ('09', '27'):
                with self.subTest(status=status, satellites=satellites):
                    raw = self.raw.decode()[1:].split('*')[0].split(',')
                    raw[7] = satellites
                    self.rtk.ntrip.set_gga(sentence(','.join(raw)).decode().strip(), self.gps)
                    self.assertEqual(self.fields()[6:8], [quality, satellites])
                    self.assertEqual(self.rtk.select(self.gps)['fix']['sat'], 10)
                    self.assertEqual(self.gps['fix']['sat'], 12)

    def test_rejected_rtk_sends_original_gga(self):
        cases = [('solution_at', 90), ('last_msm', 90),
                 ('solution', {**self.sol, 'status':5}),
                 ('solution', {**self.sol, 'ratio':1}),
                 ('solution', {**self.sol, 'sat':3}),
                 ('solution', {**self.sol, 'sigma_horizontal':30}),
                 ('solution', {**self.sol, 'sigma_up':30}),
                 ('solution', {**self.sol, 'lat':40.0017, 'ratio':18.4}),
                 ('solution', {**self.sol, 'age':30}),
                 ('solution', {**self.sol, 'epoch':self.sol['epoch']-2})]
        expected = sentence(self.raw.decode()[1:].split('*')[0].replace('GNGGA', 'GPGGA'))
        for key, value in cases:
            with self.subTest(key=key, value=value):
                old = getattr(self.rtk, key)
                setattr(self.rtk, key, value)
                self.assertEqual(self.rtk.ntrip.get_gga(), expected)
                setattr(self.rtk, key, old)
        for at in (None, 80):
            self.rtk.ntrip.last_frame = at
            self.assertEqual(self.rtk.ntrip.get_gga(), expected)

    def test_reset_receiver_loss_and_frozen_raw_expire(self):
        self.rtk.reset()
        self.assertEqual(self.fields()[6], '1')
        self.rtk.receiver_lost()
        self.assertIsNone(self.rtk.ntrip.get_gga())
        self.clock.return_value = 104
        self.rtk.ntrip.set_gga(self.raw.decode().strip(), {**self.gps, 'fix_age':4})
        self.assertEqual(self.fields()[6], '1')
        self.clock.return_value = 106
        self.assertIsNone(self.rtk.ntrip.get_gga())

    def test_configured_distance_controls_ntrip_and_position_together(self):
        self.rtk.solution = {**self.sol, 'lat':40.0003, 'lon':116.}
        for limit, accepted in ((30, False), (40.5, True)):
            with self.subTest(limit=limit):
                self.rtk.c['rtk_max_gga_distance'] = limit
                self.assertEqual(self.rtk.select(self.gps)['rtk_used'], accepted)
                self.assertEqual(self.fields()[6], '4' if accepted else '1')

    def test_missing_geoid_does_not_report_ellipsoid_as_altitude(self):
        gps = {**self.gps, 'fix':{**self.gps['fix'], 'geoid_separation':None}}
        self.rtk.ntrip.set_gga(self.raw.decode().strip(), gps)
        f = self.fields()
        self.assertEqual(f[6], '4')
        self.assertEqual(f[9:13], ['', 'M', '', 'M'])

    def test_coordinate_and_utc_rounding_carry(self):
        fix = self.rtk.select(self.gps)['fix']
        fix.update(lat=-12.9999999999, lon=-179.9999999999,
                   epoch=fix['epoch']+43199.9999)
        f = position_gga(fix, -6, '12').decode()[1:].split('*')[0].split(',')
        self.assertEqual(tod(f[1]), 0)
        self.assertEqual(f[2:6], ['1300.0000000', 'S', '18000.0000000', 'W'])

    def test_stream_sends_raw_then_fix_float_and_fallback(self):
        sent = []
        rtk = self.rtk
        test = self

        class CasterSocket:
            reads = 0

            def sendall(self, data):
                sent.append(data)

            def settimeout(self, timeout):
                pass

            def close(self):
                pass

            def recv(self, size):
                self.reads += 1
                if self.reads == 1:
                    return b'ICY 200 OK\r\n'
                if self.reads == 5:
                    rtk.stop.set()
                else:
                    elapsed = (self.reads-1)*5
                    test.clock.return_value = 100+elapsed
                    gps = {**test.gps, 'fix':{**test.gps['fix'], 'epoch':test.sol['epoch']+elapsed}}
                    rtk.ntrip.set_gga(test.raw.decode().strip(), gps)
                    rtk.solution = {**test.sol, 'epoch':gps['fix']['epoch'],
                                    'status':2 if self.reads == 3 else 1,
                                    'ratio':1 if self.reads == 4 else 5}
                    rtk.solution_at = rtk.last_msm = rtk.ntrip.last_frame = 100+elapsed
                raise socket.timeout()

        with patch('pftracker.ntrip.socket.create_connection', return_value=CasterSocket()):
            rtk.ntrip.stream('AUTO')
        self.assertIn(b'Ntrip-GGA: $GPGGA,120000,4000,N,11600,E,1,', sent[0])
        self.assertEqual([line.decode().split(',')[6] for line in sent[1:]], ['1', '4', '5', '1'])
        self.assertEqual([line.decode().split(',')[7] for line in sent[1:]], ['12']*4)


class FallbackTests(unittest.TestCase):
    def test_sampler_never_replays_older_epoch_after_source_change(self):
        sampler=Sampler(DEFAULTS)
        gga={'valid':True,'fix':{'epoch':100,'speed':None}}
        self.assertIsNotNone(sampler.choose(gga,0))
        self.assertIsNone(sampler.choose({'valid':True,'fix':{'epoch':99,'speed':None}},10))
        self.assertIsNotNone(sampler.choose({'valid':True,'fix':{'epoch':101,'speed':None}},11))

    def test_native_configuration_has_no_space_in_values_or_secrets(self):
        rtk=RTK({**DEFAULTS,'ntrip_password':'private-test'},threading.Event())
        conf=rtk.configuration([1234,1235,1236])
        self.assertIn('inpstr1-path =127.0.0.1:1234\n',conf)
        self.assertIn('pos1-dynamics =on\n',conf)
        self.assertNotIn('= ',conf)
        self.assertNotIn('private-test',conf)

    def setUp(self):
        self.gga=dict(valid=True,reason='valid fix',fix_age=0,
                      fix=dict(epoch=1795000000,lat=40.,lon=116.,quality=1,sat=12,hdop=.8,
                               speed=0,bearing=0,altitude=50,geoid_separation=-6))
        self.sol=dict(epoch=1795000000,lat=40.0001,lon=116.0001,ellipsoid_height=44.,
                      status=1,sat=10,sigma_horizontal=.02,sigma_up=.04,age=.5,ratio=5)

    def choose(self,sol=None,sa=.1,ca=.5,ma=.1,c=None):
        return select_position(self.gga,self.sol if sol is None else sol,sa,ca,ma,c or DEFAULTS)

    def test_good_rtk_and_altitude_reference(self):
        out=self.choose()
        self.assertTrue(out['rtk_used']);self.assertEqual(out['fix']['quality'],4)
        self.assertEqual(out['fix']['altitude'],50.)
        self.assertEqual(self.gga['fix']['quality'],1)

    def test_stale_disconnect_poor_float_and_spp_fall_back(self):
        cases=[self.choose(sa=10),self.choose(ca=None),self.choose(ma=10),
               self.choose(sol={**self.sol,'status':5}),
               self.choose(sol={**self.sol,'sigma_horizontal':30}),
               self.choose(sol={**self.sol,'ratio':1}),
               self.choose(sol={**self.sol,'age':30}),
               self.choose(sol={**self.sol,'epoch':1795000100}),
               self.choose(sol={**self.sol,'status':2},c={**DEFAULTS,'rtk_allow_float':False})]
        for out in cases:
            self.assertEqual(out['source'],'gga');self.assertTrue(out['valid'])
            self.assertEqual(out['fix'],self.gga['fix'])

    def test_no_fake_position_when_both_invalid(self):
        gga={**self.gga,'valid':False,'reason':'no fix'}
        out=select_position(gga,None,None,None,None,DEFAULTS)
        self.assertFalse(out['valid'])

    def test_false_fix_and_float_rejected_despite_small_sigma_and_high_ratio(self):
        # Road-test failure: roughly 190 m offset with sub-metre reported sigma.
        for status in (1, 2):
            with self.subTest(status=status):
                out = self.choose(sol={**self.sol, 'lat':40.0017, 'status':status,
                                       'sigma_horizontal':.21, 'ratio':18.4})
                self.assertFalse(out['rtk_used'])
                self.assertEqual(out['fix'], self.gga['fix'])
                self.assertEqual(out['fallback_reason'], 'RTK/GGA position disagreement')

    def test_epoch_travel_allowance_uses_knots_without_moving_coordinates(self):
        self.gga['fix']['speed'] = 120/1.852
        sol = {**self.sol, 'lat':40.00045, 'lon':116., 'epoch':self.sol['epoch']-1}
        out = self.choose(sol=sol)
        self.assertTrue(out['rtk_used'])
        self.assertEqual(out['fix']['lat'], sol['lat'])
        self.assertEqual(out['fix']['epoch'], sol['epoch'])
        # Speed grants no allowance at the same epoch, nor for a larger jump.
        self.assertFalse(self.choose(sol={**sol, 'epoch':self.sol['epoch']})['rtk_used'])
        self.assertFalse(self.choose(sol={**sol, 'lat':40.0008})['rtk_used'])
        self.gga['fix']['speed'] = None
        self.assertFalse(self.choose(sol=sol)['rtk_used'])

    def test_distance_configuration_upgrade_and_validation(self):
        self.assertEqual(validate({})['rtk_max_gga_distance'], 30)
        for limit in (1, 20.5, 200):
            self.assertEqual(validate({'rtk_max_gga_distance':limit})['rtk_max_gga_distance'], limit)
        for limit in (0, -1, 200.1, float('nan'), float('inf'), True, '30'):
            with self.subTest(limit=limit), self.assertRaisesRegex(ValueError, 'rtk_max_gga_distance'):
                validate({'rtk_max_gga_distance':limit})

    def test_cross_check_cannot_be_bypassed_by_invalid_gga(self):
        for raw in (None, self.gga['fix']):
            out = select_position({**self.gga, 'valid':False, 'fix':raw},
                                  self.sol, .1, .1, .1, DEFAULTS)
            self.assertFalse(out['valid'])
            self.assertFalse(out['rtk_used'])
            self.assertEqual(out['fallback_reason'], 'RTK requires valid GGA cross-check')

    def test_spatial_check_across_dateline_and_bad_diagnostic_values(self):
        self.gga['fix'].update(lat=0., lon=179.99995)
        sol = {**self.sol, 'lat':0., 'lon':-179.99995}
        check = position_consistency(self.gga, sol)
        self.assertAlmostEqual(check['distance'], 11.1195, places=3)
        self.assertTrue(self.choose(sol=sol)['rtk_used'])
        self.assertIsNone(position_consistency(self.gga, {**sol, 'lat':float('nan')}))
        self.assertIsNone(position_consistency(self.gga, {**sol, 'epoch':sol['epoch']-2}))

    def test_solution_parse_and_config_validation(self):
        line='2026/11/18 10:00:00.000,40,116,44,1,10,.02,.03,.04,0,0,0,.5,5'
        self.assertEqual(parse_solution(line)['status'],1)
        with self.assertRaises(ValueError):parse_solution(line.replace(',40,',',nan,'))
        for changed in ({'rtk_enabled':True},{'ntrip_host':'host\r\nAuthorization: injected'},
                        {'ntrip_mountpoint':'AUTO\r\n'}, {'ntrip_password':'secret\n'}):
            with self.assertRaises(ValueError):validate(changed)


if __name__=='__main__':unittest.main()
