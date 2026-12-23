from contextlib import redirect_stderr
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import adsl2_init as init
import adsl2_messages as msg
import bitloading
import phy
from tools import adsl_files as files


class FileFrames(unittest.TestCase):
    def test_file_boundaries(self):
        for n in (0, 1, files.CHUNK, files.CHUNK+1, 2*files.CHUNK):
            data = bytes(n)
            self.assertEqual(files.assemble(files.segments(data)), data)
        a, b = files.segments(bytes(files.CHUNK+1))
        for broken in ([], [a], [b], [a, a], [a, b, b], [a[:-1], b], [b'?']):
            with self.assertRaises(init.InitError):
                files.assemble(broken)

    def test_no_output_on_failure_or_alias(self):
        with TemporaryDirectory() as tmp, redirect_stderr(io.StringIO()):
            src, dst = Path(tmp)/'in', Path(tmp)/'out'
            src.write_bytes(b'original')
            os.link(src, dst)
            args = ['--input', str(src), '--output', str(dst)]
            with self.assertRaises(SystemExit) as caught:
                files.main(args)
            self.assertEqual(caught.exception.code, 2)
            dst.unlink()
            dst.write_bytes(b'previous')
            with patch.object(files, 'Session', side_effect=init.InitError('no sync')):
                with self.assertRaises(SystemExit) as caught:
                    files.main(args)
            self.assertEqual(caught.exception.code, 1)
            self.assertEqual(dst.read_bytes(), b'previous')

    def test_stale_ack_cannot_retire_data(self):
        modem = Mock(tx_data=0, showtime_packets=[])
        modem.source.queue = []
        sender = files.Sender(modem, b'new!', b'D', b'hello', 100)
        sender.poll()
        peer = files.flow.Endpoint(b'U', b'')
        self.assertTrue(peer.accept(modem.submit.call_args.args[0][0][4:]))
        ack, = peer.launch(0, 1)
        modem.showtime_packets.append(b'old!'+ack)
        sender.poll()
        self.assertFalse(sender.flow.done)
        modem.showtime_packets.append(b'new!'+ack)
        sender.poll()
        self.assertTrue(sender.flow.done)
        self.assertEqual(sender.flow.repeats, 0)

    def test_sync_constellation(self):
        table = (bitloading.Entry(0, 0), bitloading.Entry(0, 256),
                 bitloading.Entry(4, 512), bitloading.Entry(0, 512))
        normal = msg.sync_bins('down', table, pilot=4)
        flipped = msg.sync_bins('down', table, pilot=4, inverted=True)
        self.assertNotIn(1, normal)
        self.assertAlmostEqual(abs(normal[2])**2, .5)
        self.assertEqual(normal[3], msg.reverb('down', [3])[3])
        for k in (2, 3):
            self.assertEqual(flipped[k], -normal[k])
        self.assertEqual(flipped[4], normal[4])
        self.assertEqual(normal[4], 1+1j)


class LiveSession(unittest.TestCase):
    def test_sync_changes_and_erased_marker(self):
        result = init.initialize(profile=phy.G992_3_A, delay=750, reverse_delay=370,
                                 central=init.Config(sync_flips=frozenset({1, 4})),
                                 remote=init.Config(sync_flips=frozenset({2})), showtime_symbols=1)
        c, r = result.central, result.remote
        self.assertTrue(result.showtime)
        self.assertEqual(r.far['down_params'][0].table[r.pilot-1], bitloading.Entry(0, 512))
        c.submit([bytes(range(256))*200])
        while r.rx_sync < 2 or c.rx_sync < 2:
            result.step()
        self.assertTrue(r.sync_inverted)
        self.assertFalse(c.sync_inverted)
        # Replace only the third downstream sync with silence at the PCM source.
        original = c.line_out.send

        def erase(bins, prefixed):
            original({} if c.tx_sync == 3 and c.tx_data == 204 else bins, prefixed)

        with patch.object(c.line_out, 'send', erase):
            while r.rx_sync < 6 or c.rx_sync < 6:
                result.step()
        self.assertEqual((r.sync_changes, r.sync_misses, r.sync_inverted), (2, 1, False))
        self.assertEqual((c.sync_changes, c.sync_misses, c.sync_inverted), (1, 0, True))
        self.assertEqual(r.showtime_packets, [bytes(range(256))*200])
        for e in (c, r):
            self.assertEqual(e.report.uncorrectable, 0)
            self.assertEqual(e.report.crc_errors, 0)
            self.assertLessEqual(0, e.rx_data-68*e.rx_sync)
            self.assertLessEqual(e.rx_data-68*e.rx_sync, 68)

    def test_two_way_slip_and_selective_repeat(self):
        session = files.Session('2', metres=3000, trellis=False, reliable=True)
        c, r = session.call.central, session.call.remote
        pair = bytes(range(256))*134, bytes(range(199))*35
        self.assertEqual(session.transfer(*pair), pair)
        self.assertEqual(session.repeats, 0)
        # Drop across a symbol boundary in one direction, insert in the other.
        c.line_in.schedule_slip(18*c.profile.symbol-3, -9)
        r.line_in.schedule_slip(20*r.profile.symbol+145, 9)
        self.assertEqual(session.transfer(*pair), pair)
        self.assertEqual((c.sync_shift, r.sync_shift), (-9, 9))
        self.assertTrue(0 < session.repeats < 16)
        self.assertGreater(c.report.uncorrectable, 0)
        self.assertGreater(r.report.uncorrectable, 0)
        self.assertEqual(session.retrains, 0)
        session.idle(140)
        self.assertEqual(session.transfer(b'', b''), (b'', b''))
        self.assertEqual(session.repeats, 0)
        self.assertEqual((c.sync_adjustments, r.sync_adjustments), (1, 1))

    def test_resume_on_weaker_channel(self):
        session = files.Session('2', metres=3000, retrain=True)
        old = session.call.remote
        line = old.line_in
        before = session.rates[0]
        original = line.send
        changed = []

        def fade(points, prefixed):
            # Let several PDUs and their reverse ACKs through before the hit.
            if not changed and old.rx_data >= 180:
                for k in line.gain:
                    line.gain[k] *= 10**(-8/20)
                changed.append(line.gain.copy())
            original(points, prefixed)

        data = bytes(range(256))*200
        with patch.object(line, 'send', fade):
            self.assertEqual(session.transfer(data, b'reply'), (data, b'reply'))
        self.assertEqual(old.sync_run_missed, 3)
        self.assertEqual(session.retrains, 1)
        self.assertIs(session.call.remote.line_in, line)
        self.assertEqual(line.gain, changed[0])
        self.assertLess(session.rates[0], before)
        self.assertTrue(0 < session.repeats <= 16)
        # Fewer data cells sent on the new connection than the whole file needs.
        self.assertLess(session.call.central.source.sent*48, len(data))
        self.assertEqual(session.transfer(b'another', b'file'), (b'another', b'file'))
        self.assertEqual(session.repeats, 0)

    def test_reuse_and_timeout(self):
        session = files.Session('2', metres=3000, trellis=False, vci=100)
        c, r = session.call.central, session.call.remote
        initial = c.line_in.base
        data = bytes(range(256))*277
        self.assertEqual(session.transfer(data, b''), (data, b''))
        session.idle(300)
        self.assertEqual(session.transfer(b'', data[:8047]), (b'', data[:8047]))
        self.assertGreater(c.line_in.base, initial)
        for e in (c, r):
            self.assertLessEqual(len(e.line_in.samples), 384*e.n)
            self.assertEqual(e.sync_misses, 0)
            self.assertEqual(e.report.crc_errors, 0)
            self.assertEqual(sum(s.endswith('SHOWTIME') for s, _, _ in e.states), 1)
        # A PDU addressed to another VC must not be reported as delivered.
        c.config.vci = 101
        with self.assertRaisesRegex(init.InitError, 'timed out'):
            session.transfer(b'not for this receiver')
        with self.assertRaisesRegex(init.InitError, 'reconnect'):
            session.transfer(b'late')
