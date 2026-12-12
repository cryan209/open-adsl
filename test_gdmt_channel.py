"""Independent sample-level checks for Annex A channel analysis."""
import binascii
import math
import random
import unittest
from unittest.mock import patch

from bitloading import UNITY, allocate, fit
from dmt import N, SYMBOL, spectrum
from gdmt_init import (Endpoint, Equalizer, Link, MEDLEY_WINDOW, MedleyMeter,
                       c_medley, down_signal, initialize)
from gdmt_messages import MessageError, bits_to_bytes, check_crc, decode_c_rates
from gdmt_training import C_BINS, PILOT_BIN, c_reverb_bins
from firmware_fft import needs_exact_transform


class ChannelAnalysisTests(unittest.TestCase):
    @needs_exact_transform("identical tables off the interferer; 0.04 dB jitter flips threshold tones")
    def test_narrowband_medley_noise_reduces_loading_only_at_interferer(self):
        k = 100
        clean = MedleyMeter("down", range(1, 256))
        impaired = MedleyMeter("down", range(1, 256))
        rng = random.Random(134)
        theta = [2 * math.pi * k * n / N for n in range(SYMBOL)]
        for i in range(MEDLEY_WINDOW):
            ref = c_medley(i, 2)
            pcm = [0.45 * x + rng.gauss(0, 0.035) for x in ref]
            # A real sinusoid has conjugate FFT bins. Vary phase each symbol
            # so the estimator sees interference, not a fixed channel response.
            phase = rng.uniform(0, 2 * math.pi)
            jammed = [x + 0.035 * math.cos(t + phase) for x, t in zip(pcm, theta)]
            clean.push(None, pcm, i)
            impaired.push(None, jammed, i)
        snr_clean, _ = clean.result()
        snr_impaired, _ = impaired.result()
        self.assertGreater(snr_clean[k] - snr_impaired[k], 15)
        for neighbor in (k - 1, k + 1):
            self.assertAlmostEqual(snr_clean[neighbor], snr_impaired[neighbor], delta=0.05)

        pilots = {PILOT_BIN: UNITY}
        clean_table = allocate("r", snr_clean, pilots=pilots)
        weak_table = allocate("r", snr_impaired, pilots=pilots)
        self.assertGreater(clean_table[k - 1].bits, 2)
        self.assertLess(weak_table[k - 1].bits, clean_table[k - 1].bits)
        self.assertEqual([i for i, rows in enumerate(zip(clean_table, weak_table), 1)
                          if rows[0] != rows[1]], [k])

        budget = sum(e.bits for e in weak_table) - 8
        fitted = fit("r", snr_impaired, budget, pilots=pilots)
        self.assertEqual(sum(e.bits for e in fitted), budget)
        self.assertEqual((fitted[PILOT_BIN - 1].bits, fitted[PILOT_BIN - 1].gain), (0, UNITY))

    def test_full_exchange_agrees_on_tables_with_narrowband_noise(self):
        # A constant-frequency interferer on the downlink only. Its phase
        # advances through skipped samples as well as observed samples.
        k = 100
        tone = tuple(0.02 * math.cos(2 * math.pi * k * n / N) for n in range(N))

        class InterferenceLink(Link):
            def __init__(self, delay, gain, noise, seed):
                super().__init__(delay, gain, noise, seed)
                self.sample = 0

            def read(self, n):
                pcm = super().read(n)
                start = self.sample
                self.sample += n
                return [x + tone[(start + i) % N] for i, x in enumerate(pcm)]

            def skip(self, n):
                super().skip(n)
                self.sample += n

        # initialize constructs its upstream Link first and downstream second.
        links = iter((Link, InterferenceLink))
        with patch("gdmt_init.Link", side_effect=lambda *args: next(links)(*args)):
            result = initialize(gain=-0.5, reverse_gain=0.42, noise=0.005,
                                delay=1019, reverse_delay=967)
        self.assertTrue(result.showtime, (result.central_reason, result.remote_reason))
        for tables in (result.down_table, result.up_table):
            self.assertEqual(*tables)
            self.assertGreater(sum(row.bits for row in tables[0]), 0)
        downstream = result.down_table[0]
        self.assertLess(downstream[k - 1].bits, downstream[k - 2].bits)
        self.assertLess(downstream[k - 1].bits, downstream[k].bits)
        self.assertEqual(downstream[PILOT_BIN - 1].bits, 0)

    def test_c_rates1_pcm_layout_and_crc1(self):
        # Table 10-5: each option is ten BF, ten BI, then ten latency bytes.
        # Assemble an independent wire fixture, not encode_c_rates output.
        rates = ((128, 24), (96, 16), (64, 8), (32, 4))
        body = b"".join(bytes(10) + bytes((down, 0, 0, 0, 0, 0, 0, up, 0, 0))
                        + bytes((0, 16, 1, 32, 0, 0, 8, 1, 8, 0))
                        for down, up in rates)
        # CRC16/XMODEM reads MSB first; reverse each LSB-first wire octet.
        crc = binascii.crc_hqx(bytes(int(f"{b:08b}"[::-1], 2) for b in body), 0)
        wire = [(b >> n) & 1 for b in b"\x55" * 4 + body for n in range(8)]
        wire += [(crc >> n) & 1 for n in range(15, -1, -1)]
        self.assertEqual(len(wire), 1008)

        n_pcb, delay = 2, 778
        reverb = down_signal("reverb", n_pcb)
        segue = down_signal("segue", n_pcb)
        for corrupt in (False, True):
            with self.subTest(corrupt=corrupt):
                link = Link(delay, -0.43, 0.015, seed=33)
                # Acquire from unprefixed REVERB, as the receiver does.
                reference_blocks = 24
                for _ in range(reference_blocks):
                    link.write(reverb[-N:])
                for i, bit in enumerate(wire):
                    actual = bit ^ (corrupt and i == 32 + 80)
                    link.write(segue if actual else reverb)
                link.skip(3 * N)
                coeff = [spectrum(link.read(N)) for _ in range(12)]
                mean = {i: sum(s[i] for s in coeff) / len(coeff) for i in range(1, 256)}
                eq = Equalizer(mean, c_reverb_bins(), C_BINS)
                self.assertEqual(eq.boundary, delay % N)
                link.skip(reference_blocks * N + delay - 15 * N)
                endpoint = Endpoint(None, link, None, [])
                observed = endpoint.bits_1(eq, (link.read(SYMBOL) for _ in wire))
                self.assertEqual(bits_to_bytes(observed[:32]), b"\x55" * 4)
                if corrupt:
                    with self.assertRaisesRegex(MessageError, "C-CRC1 CRC error"):
                        check_crc(observed[32:], "C-CRC1")
                else:
                    received = bits_to_bytes(check_crc(observed[32:], "C-CRC1"))
                    self.assertEqual(received, body)
                    options = decode_c_rates(received)
                    self.assertEqual(tuple((o.bi[0], o.bi[7]) for o in options), rates)


if __name__ == "__main__":
    unittest.main()
