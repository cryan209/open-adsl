"""The DSL-502T firmware from power-on reset to link-up, with nothing resumed.

Needs the native kernels (about a minute; hours in Python) and the image.
"""
import os
import unittest
from pathlib import Path

from tools.ar7 import native
from tools.ar7.line import DSP_MHZ, FRAME_RATE, Noise, boot, connections, replay, waveform
from tools.ar7.loop import PPM_PER_STEP, Fault, noise_snr, parse_loop, steering
from tools.ar7.tidsl import parse


@unittest.skipUnless(os.getenv("AR7_DLINK_DSP"), "original firmware not provided")
@unittest.skipUnless(native.available(), "native kernels not built")
class ColdStart(unittest.TestCase):
    def cold(self, frame_cycles, noise=Noise(), network=None, ended=None, clock_ppm=0.0):
        cpu = boot(parse(Path(os.environ["AR7_DLINK_DSP"]).read_bytes()))
        result = replay(cpu, waveform("c-tones", 2208000, 12000), 45000, rate=2208000, handshake="duplex",
                        fft_input=True, flag_delay_blocks=8, respond_to_tx=True, negotiate=True,
                        showtime_superframes=3, frame_cycles=frame_cycles, noise=noise,
                        network=network, ended=ended, clock_ppm=clock_ppm)
        self.assertEqual(result.reason, "sustained Showtime")
        self.assertTrue(result.connected)
        for key in ("hec_errors", "damaged_cells", "byte_errors"):
            self.assertEqual(result.downstream_data[key], 0)
        for key in ("uncorrectable", "hec_errors", "damaged_cells", "sequence_gaps"):
            self.assertEqual(result.upstream_data[key], 0)
        # An upstream codeword of several symbols costs the first superframe's CRC.
        self.assertEqual(result.upstream_data["crc_errors"], int(network is not None))
        return result

    def silent(self, frame_cycles):
        result = self.cold(frame_cycles)
        self.assertEqual((result.downstream_kbps, result.upstream_kbps), (7616, 1120))
        self.assertEqual([(f, m[0]) for f, m in result.host_messages][-2:], [(39299, 0x03), (39359, 0x12)])
        self.assertEqual(result.cell_counts, {"up_good": 127, "up_idle": 8, "down_good": 647, "down_idle": 0,
                                              "down_bad_hec": 1, "down_overflow": 0})

    def test_link_up_with_the_foreground_program(self):
        self.silent(round(DSP_MHZ * 1e6 / FRAME_RATE))

    def test_link_up_with_the_foreground_parked(self):
        self.silent(0)

    def test_noise_lowers_the_agreed_rates(self):
        result = self.cold(round(DSP_MHZ * 1e6 / FRAME_RATE), Noise(down_db=30, up_db=30))
        self.assertEqual((result.downstream_kbps, result.upstream_kbps), (5184, 320))

    def test_four_kilometres_of_cable(self):
        chosen = []
        result = self.cold(round(DSP_MHZ * 1e6 / FRAME_RATE), Noise(*noise_snr(-140)), parse_loop("4000"),
                           lambda cpu, *_: chosen.extend(cpu.guest_byte(0x80011090 + n) for n in range(256)))
        self.assertEqual((result.downstream_kbps, result.upstream_kbps), (3072, 928))
        # The firmware takes each tone from the better of its two receive paths. The
        # second has the echo canceller, so it wins next to the upstream band.
        self.assertEqual(set(chosen), {0, 1})
        self.assertEqual(chosen[33:64], [1] * 31)
        self.assertEqual(chosen[64], 0)     # The pilot.
        self.assertGreater(sum(chosen), 100)

    def test_two_clocks(self):
        """The firmware makes up for a crystal 50 ppm off, and the link is as fast as ever."""
        steps = []
        result = self.cold(round(DSP_MHZ * 1e6 / FRAME_RATE), Noise(*noise_snr(-140)), parse_loop("1000"),
                           lambda cpu, *_: steps.append(steering(cpu) / PPM_PER_STEP), 50.0)
        self.assertEqual((result.downstream_kbps, result.upstream_kbps), (7616, 1312))
        self.assertAlmostEqual(steps[0], 100, delta=2)

    def test_five_and_a_half_kilometres_of_cable(self):
        """With this noise it failed in training before the echo canceller was modelled."""
        result = self.cold(round(DSP_MHZ * 1e6 / FRAME_RATE), Noise(*noise_snr(-140)), parse_loop("5500"))
        self.assertEqual((result.downstream_kbps, result.upstream_kbps), (352, 544))

    def test_crosstalk_from_other_adsl_pairs(self):
        result = self.cold(round(DSP_MHZ * 1e6 / FRAME_RATE),
                           Noise(*noise_snr(-140), crosstalk=(("adsl", 24),)), parse_loop("1000"))
        # 1376 down before the analog equaliser was modelled.
        self.assertEqual((result.downstream_kbps, result.upstream_kbps), (5760, 992))

    def test_a_dropout_loses_and_regains_cell_sync(self):
        cpu = boot(parse(Path(os.environ["AR7_DLINK_DSP"]).read_bytes()))
        result = replay(cpu, waveform("c-tones", 2208000, 12000), 45000, rate=2208000, handshake="duplex",
                        fft_input=True, flag_delay_blocks=8, respond_to_tx=True, negotiate=True,
                        showtime_superframes=11, frame_cycles=round(DSP_MHZ * 1e6 / FRAME_RATE),
                        noise=Noise(*noise_snr(-140)), network=parse_loop("4000"), faults=(Fault(200, 1), Fault(300, 100)))
        self.assertEqual(result.reason, "recovered")
        self.assertTrue(result.connected)
        self.assertIsNone(result.left_showtime)
        # The firmware repairs the single lost symbol, in superframe 3.
        self.assertEqual([n for n, bad in enumerate(result.superframe_errors, 1) if bad], [5, 6, 7])
        # Its bytes are spread over 16 codewords of two symbols each.
        self.assertGreaterEqual(result.downstream_data["corrected"], 16)
        # Not yet synchronised, synchronised, lost in the dropout, regained.
        self.assertEqual([m[0] for _, m in result.host_messages if m[0] in (0x12, 0x13)],
                         [0x13, 0x12, 0x13, 0x12])

    def test_redial_after_the_link_drops(self):
        """The second try loses the signal while it trains its equalisers, and fails."""
        cpu = boot(parse(Path(os.environ["AR7_DLINK_DSP"]).read_bytes()))
        first, second, third = connections(
            cpu, waveform("c-tones", 2208000, 12000), 65000, 2, rate=2208000, handshake="duplex",
            fft_input=True, flag_delay_blocks=8, respond_to_tx=True, negotiate=True,
            showtime_superframes=5, frame_cycles=round(DSP_MHZ * 1e6 / FRAME_RATE),
            noise=Noise(*noise_snr(-140)), network=parse_loop("4000"), faults=(Fault(700, 4000), Fault(34000, 3000)))
        self.assertEqual((first.reason, first.left_showtime), ("502T dropped the link", 2140))
        self.assertFalse(first.connected)
        self.assertEqual(second.reason, "502T gave up in state 87 (C-REVERB-RA timed out before R-SEGUE-RA)")
        self.assertEqual(third.reason, "sustained Showtime")
        self.assertTrue(third.connected)
        self.assertEqual((third.downstream_kbps, third.upstream_kbps), (3072, 928))


if __name__ == "__main__":
    unittest.main()
