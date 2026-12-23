import math
import unittest
from unittest.mock import patch

import adsl2_clock as clock
import adsl2_init as init
import dmt
from tools.adsl_files import Session


class SamplerTests(unittest.TestCase):
    def test_grid_near_nyquist_and_history(self):
        def read():
            wire = clock.Wire(75, False)
            for _ in range(3):
                wire.append({511: 1}, 1., 1024, 64)
            x, step = wire.window(0, .125, 0)
            first = wire.read(0, x, step, 0, [0.]*1088)
            wire.trim(1000)
            x, step = wire.window(1088, 0, 0)
            second = wire.read(1088, x, step, 1000, [0.]*1088)
            return first+second
        result = read()
        with patch.object(dmt, 'native', return_value=None):
            self.assertEqual(read(), result)
        # Exclude the prefix discontinuity; compare to an analytic sinusoid.
        for i in range(10, 1086):
            expected = math.cos(math.tau*511*(.125+i/1.000075-64)/1024)
            self.assertAlmostEqual(result[i], expected, delta=.0005)

    def test_clock_limits_and_continuity(self):
        for bad in (-101, 101, math.nan):
            with self.assertRaises(ValueError):
                clock.Wire(bad, False)
        wire = clock.Wire(-100, True)
        t = wire.arrived(2_000_000)
        wire.set_rate(95, 2_000_000)
        self.assertEqual(t, wire.arrived(2_000_000))
        self.assertAlmostEqual(wire.arrived(3_000_000)-t, 1_000_095)

    def test_phase_slope_without_oscillator_input(self):
        tones = (12, 24, 30)
        blocks = [{k: dmt.rotation(k, -i*48e-6, 1) for k in tones} for i in range(64)]
        self.assertAlmostEqual(clock.acquire(blocks, tones), 48e-6, places=11)


class LiveClocks(unittest.TestCase):
    def test_free_running_control(self):
        with self.assertRaisesRegex(init.InitError, 'COMB'):
            Session('2', clock_ppm=40, clock_recovery=False)

    def test_track_changing_crystal(self):
        session = Session('2', clock_ppm=40)
        c, r = session.call.central, session.call.remote
        self.assertAlmostEqual(r.timing.acquired*1e6, 40, delta=.1)
        self.assertAlmostEqual(c.timing.acquired*1e6, -40, delta=.1)
        for ppm in range(39, -21, -1):
            session.call.set_clock_ppm(ppm)
            session.idle(20)
        pair = b'd'*32000, b'u'*15000
        self.assertEqual(session.transfer(*pair), pair)
        for e, ppm in ((c, 20), (r, -20)):
            self.assertAlmostEqual(e.timing.ppm, ppm, delta=.1)
            self.assertEqual(e.report.crc_errors, 0)
            self.assertEqual(e.report.uncorrectable, 0)
            self.assertEqual(e.sync_misses, 0)
            self.assertEqual(e.sync_adjustments, 0)
            self.assertEqual(len(e.line_in.wire.grid), 4*len(e.line_in.samples)+3)

    def test_remote_dac_tracks_downstream(self):
        session = Session('2', clock_ppm=-80, loop_timing=True)
        c, r = session.call.central, session.call.remote
        self.assertTrue(r.dac_locked)
        pair = bytes(range(256))*64, bytes(range(251))*32
        self.assertEqual(session.transfer(*pair), pair)
        self.assertAlmostEqual(r.timing.ppm, -80, delta=.1)
        self.assertAlmostEqual(c.timing.ppm, 0, delta=.1)
        self.assertAlmostEqual(c.line_in.wire.scale, 1., delta=1e-7)
        # Channel estimation must happen after adjusting to the steered DAC.
        self.assertGreater(session.rates[1], 1300)
        self.assertEqual(c.report.crc_errors, 0)

    def test_plus_independent_clocks(self):
        session = Session('2+', clock_ppm=-90)
        pair = bytes(range(256))*80, bytes(range(251))*72
        self.assertEqual(session.transfer(*pair), pair)
        for e, ppm in ((session.call.central, 90), (session.call.remote, -90)):
            self.assertAlmostEqual(e.timing.ppm, ppm, delta=.1)
            self.assertEqual(e.report.uncorrectable, 0)
            self.assertEqual(e.sync_misses, 0)
