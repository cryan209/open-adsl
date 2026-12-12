"""Fractional sampling and bidirectional SHOWTIME timing recovery."""
import math
import unittest

from clock_recovery import Sampler, Waveform
from dmt import CP, N, SYMBOL, synthesize, with_prefix
from gdmt_init import Profile, initialize, run
from ghs_negotiation import AnnexA
from firmware_fft import needs_exact_transform


class SamplerTests(unittest.TestCase):
    @needs_exact_transform("a lone tone to 6e-5; the firmware IFFT gives one tone about 38 dB SNR")
    def test_fractional_waveform_matches_an_analytic_tone(self):
        k, scale, point = 255, 0.25, 1 - 1j
        bins = {k: point}
        nominal = with_prefix(synthesize(bins, scale))
        waveform = Waveform(nominal, bins, scale, None)
        for offset in (0.0, 0.375, 12.125, CP, CP + 5.625, SYMBOL - 0.375):
            angle = math.tau * k * (offset - CP) / N
            expected = scale * (math.cos(angle) + math.sin(angle))
            self.assertAlmostEqual(waveform.sample(offset), expected, delta=0.00006)

    def test_free_running_receiver_carries_fraction_between_symbols(self):
        symbols = 1000
        for ppm in (-50, 50):
            adc = Sampler(ppm)
            for _ in range(symbols):
                adc.advance(*adc.window(0.0, 0.0))
            expected = SYMBOL * symbols * (1 / (1 + ppm * 1e-6) - 1)
            self.assertAlmostEqual(adc.displacement + adc.fraction, expected, places=8)


class ShowtimeClockTests(unittest.TestCase):
    def run_link(self, ppm, recover):
        profile = Profile(showtime_superframes=12, clock_ppm=ppm, clock_recovery=recover,
                          clock_start="showtime")
        result = initialize(gain=-0.55, reverse_gain=0.67, delay=813, reverse_delay=961,
                            noise=0.005, profile=profile)
        self.assertTrue(result.showtime)
        return result.downstream, result.upstream

    def test_both_drift_directions_deliver_intact_atm_cells(self):
        for ppm in (50, -50):
            for counts, expected in zip(self.run_link(ppm, True), (ppm, -ppm)):
                with self.subTest(ppm=ppm, receive_offset=expected):
                    self.assertGreater(counts["cells"], 100)
                    for key in ("crc_errors", "uncorrectable", "hec_errors",
                                "damaged_cells", "sequence_gaps"):
                        self.assertEqual(counts[key], 0, key)
                    clock = counts["clock"]
                    self.assertTrue(clock["enabled"])
                    self.assertAlmostEqual(clock["estimated_ppm"], expected, delta=5)
                    self.assertLess(abs(clock["displacement_samples"]), 0.25)

    def test_free_running_control_loses_payload_after_clock_slips(self):
        for counts, sign in zip(self.run_link(50, False), (-1, 1)):
            clock = counts["clock"]
            self.assertFalse(clock["enabled"])
            self.assertGreater(sign * clock["displacement_samples"], CP / 2)
            self.assertGreater(counts["crc_errors"], 0)


class AcquisitionClockTests(unittest.TestCase):
    def test_recovers_from_ghs_through_training_and_payload(self):
        for ppm, ack in ((100, AnnexA.R_ACK2), (-100, AnnexA.R_ACK1)):
            with self.subTest(ppm=ppm, training=ack):
                result = run(406, gain=-0.55, reverse_gain=0.67, reverse_delay=480,
                             noise=0.005, remote_capabilities=ack | AnnexA.ATM,
                             profile=Profile(showtime_superframes=4, clock_ppm=ppm))
                self.assertTrue(result.showtime, (result.central_reason, result.remote_reason))
                for side, expected in (("C", -ppm), ("R", ppm)):
                    self.assertAlmostEqual(result.ghs_clock[side], expected, delta=3)
                    self.assertAlmostEqual(result.training_clock[side], expected, delta=0.5)
                for counts in (result.downstream, result.upstream):
                    self.assertGreater(counts["cells"], 20)
                    for key in ("crc_errors", "uncorrectable", "hec_errors",
                                "damaged_cells", "sequence_gaps"):
                        self.assertEqual(counts[key], 0, key)
