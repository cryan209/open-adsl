import unittest

import copper
from tools import radsl_link as link, radsl_stream as stream, radsl_timing as timing


class Timing(unittest.TestCase):
    def test_guard_does_not_wrap(self):
        x = [1., 2., 3.]
        self.assertEqual(stream.resample(x, 1., offset=-1, periodic=False), [0., 1., 2.])
        self.assertEqual(stream.resample(x, 1., offset=1, periodic=False), [2., 3., 0.])
        self.assertEqual(stream.resample(x, 1., offset=1), [2., 3., 1.])
        with self.assertRaises(ValueError):
            timing.Clocks(101)

    def test_control_cannot_read_physical_offset(self):
        clocks = timing.Clocks(80)
        clocks.finish(131136)
        self.assertEqual(clocks.slips, 0)
        clocks.down.rate = -40e-6
        clocks.finish(131136)
        self.assertEqual(clocks.slips, -5)

    def test_rate_change_without_phase_reset(self):
        modem = link.Link(copper.Network([copper.Cable(3000)]), ppm=40)
        down, up = bytes(range(256))*51, b'upstream'*220
        first = modem.transfer(down, up)
        self.assertEqual((first.down, first.up), (down, up))
        self.assertEqual((first.baud, first.repeats), (680000, 0))
        state = modem.clocks
        self.assertGreaterEqual(first.blocks, 3)
        self.assertAlmostEqual(state.down.rate*1e6, 40, delta=.5)
        self.assertAlmostEqual(state.up.rate*1e6, -40, delta=.5)
        self.assertAlmostEqual(state.drift, state.elapsed*40e-6, places=6)
        self.assertAlmostEqual(state.drift, state.slips, delta=.6)
        previous, elapsed = state.drift, state.elapsed
        state.set_rate(-65)
        second = modem.transfer(b'reply', b'still connected')
        self.assertIs(modem.clocks, state)
        self.assertEqual((second.down, second.up), (b'reply', b'still connected'))
        self.assertAlmostEqual(state.drift, previous-(state.elapsed-elapsed)*65e-6, places=6)
        self.assertAlmostEqual(state.down.rate*1e6, -65, delta=.5)
        self.assertAlmostEqual(state.up.rate*1e6, 65, delta=.5)
        self.assertAlmostEqual(state.drift, state.slips, delta=.6)

    def test_training_from_first_poll(self):
        modem = link.Link(copper.Network([copper.Cable(3000)]), ppm=-90)
        clock = modem.clocks
        modem._train(340000)
        self.assertIs(clock, modem.clocks)
        self.assertEqual(clock.elapsed, modem.line.at)
        self.assertAlmostEqual(clock.down.rate*1e6, -90, delta=.25)
        self.assertAlmostEqual(clock.up.rate*1e6, 90, delta=.25)
        self.assertAlmostEqual(clock.drift, clock.slips, delta=.6)
        self.assertIsNotNone(clock.down.reference)
        self.assertIsNotNone(clock.up.reference)
        self.assertLess(clock.slips, -50)

    def test_repoll_keeps_oscillator(self):
        modem = link.Link(copper.Network([copper.Cable(3800)]), ppm=40)
        clock = modem.clocks
        result = modem.transfer(b'hello', b'goodbye')
        self.assertEqual((result.down, result.up), (b'hello', b'goodbye'))
        self.assertEqual((result.baud, result.retries), (340000, 1))
        self.assertIs(clock, modem.clocks)
        self.assertEqual(clock.elapsed, modem.line.at)
        self.assertAlmostEqual(clock.drift, modem.line.at*40e-6, places=6)
        self.assertGreater(clock.slips, 75)

    def test_invalid_preamble(self):
        with self.assertRaises(stream.ClockLoss):
            timing.preamble_rate([0.]*10, 8)
        with self.assertRaises(stream.ClockLoss):
            timing.preamble_rate([0.]*65536, 8)

    def test_without_tracking(self):
        modem = link.Link(copper.Network([copper.Cable(3000)]), ppm=40, track=False)
        modem._train(680000)
        # --no-track leaves S0 acquisition enabled, but not payload tracking.
        before = modem.clocks.slips
        self.assertGreater(before, 0)
        central, remote = link.Endpoint(b'D', b'data'), link.Endpoint(b'U', b'reply')
        modem._burst(central, remote, 0)
        self.assertEqual(modem.clocks.slips, before)
        self.assertFalse(remote.received)
        self.assertFalse(central.received)


if __name__ == '__main__':
    unittest.main()
