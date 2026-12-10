import math
import random
import unittest

from gdmt_training import (Detector, FS, GRID, N, PILOT_BIN, c_pilot,
                           c_reverb, coefficient, power_cutback, prd, pru,
                           r_reverb, reference, run, train)
from ghs_negotiation import AnnexA


class TrainingTests(unittest.TestCase):
    def test_pilot_frequency_and_pru_spectrum(self):
        self.assertEqual(FS, 2208000)
        self.assertEqual(PILOT_BIN * GRID, 276000)
        self.assertAlmostEqual(abs(coefficient(c_pilot(), reference(64))), 0.25)
        self.assertAlmostEqual(abs(coefficient(c_pilot(), reference(63))), 0)
        self.assertEqual(pru()[:16], (1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0))
        self.assertEqual(pru()[63], pru()[0])
        v = r_reverb()
        self.assertAlmostEqual(abs(coefficient(v, reference(6))), 0)
        self.assertAlmostEqual(abs(coefficient(v, reference(32))), 0)
        self.assertAlmostEqual(abs(coefficient(v, reference(7))), math.sqrt(2) / 64)

    def test_prd_and_c_reverb1_spectrum(self):
        d = prd()
        self.assertEqual(d[:9], (1,) * 9)
        self.assertTrue(all(d[n] == d[n - 4] ^ d[n - 9] for n in range(9, 512)))
        self.assertEqual(d[511], d[0])  # Period 511, so d512 = d1.
        self.assertEqual(d[128:130], (0, 0))  # PRD already gives the pilot {+,+}.
        v = c_reverb()
        self.assertAlmostEqual(abs(coefficient(v, reference(32))), 0)
        self.assertAlmostEqual(abs(coefficient(v, reference(33))), 0.25)
        self.assertAlmostEqual(abs(coefficient(v, reference(255))), 0.25)
        pilot = coefficient(v, reference(PILOT_BIN))
        self.assertAlmostEqual(pilot, 0.25 * complex(1, 1) / math.sqrt(2))
        # Bits 2i+1, 2i+2 select X_i, Y_i through Table 7-13.
        z = coefficient(v, reference(40)) * math.sqrt(2) / 0.25
        self.assertAlmostEqual(z, complex(1 - 2 * d[80], 1 - 2 * d[81]))
        quieter = c_reverb(3)
        self.assertAlmostEqual(abs(coefficient(quieter, reference(33))),
                               0.25 * 10 ** (-6 / 20))

    def test_power_cutback_table(self):
        table = {2.99: 0, 3.0: 1, 3.99: 1, 4.5: 2, 5.0: 3, 6.5: 4,
                 7.2: 5, 8.0: 6, 8.99: 6, 12.0: 6, -20.0: 0}
        for dbm, n in table.items():
            self.assertEqual(power_cutback(dbm), n, dbm)

    def test_cutback_reaches_remote_and_pilot2(self):
        # A 3.64 dB loop loss puts 5.5 dBm on subcarriers 7-18: nPCB = 3.
        log, m = train(AnnexA.R_ACK2 | AnnexA.ATM, gain=0.658, noise=0.05)
        self.assertAlmostEqual(m.upstream_dbm, 9.14 + 20 * math.log10(0.658), delta=0.1)
        self.assertEqual(m.n_pcb, 3)
        self.assertAlmostEqual(m.downstream_psd, -46 + 20 * math.log10(0.658), delta=0.2)
        self.assertAlmostEqual(abs(coefficient(c_pilot(3), reference(PILOT_BIN))),
                               0.25 * 10 ** (-6 / 20))
        self.assertIn("C-REVERB1 (nPCB=3)", [name for _, name in log])

    def test_pilot_alone_does_not_trigger_c_reverb(self):
        d = Detector("c-reverb")
        rng = random.Random(9)
        pilot = c_pilot()
        for i in range(120):
            self.assertFalse(d.push([x + rng.gauss(0, 0.05) for x in pilot]), i)

    def test_noise_and_single_tone_do_not_trigger_reverb(self):
        d = Detector("reverb")
        rng = random.Random(421)
        for i in range(180):
            x = [0.25 * math.cos(math.tau * 10 * k / N) + rng.gauss(0, 0.05)
                 for k in range(N)]
            self.assertFalse(d.push(x), f"false lock in block {i}")

    def test_wrong_training_profile_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "R-ACK2"):
            train(AnnexA.R_ACK1 | AnnexA.ATM)

    def test_negotiation_hands_off_to_training_with_asymmetric_path(self):
        log, m = run(8534, gain=-0.27, noise=0.05,
                     reverse_gain=0.42, reverse_delay=3151)
        t = {name.split(" (")[0]: n for n, name in log}
        self.assertEqual(t["C-PILOT1"], 128)
        self.assertEqual(t["R-REVERB1"] - t["detected C-PILOT1"], 128)
        minimum_legal_rx = t["R-REVERB1"] + (8534 * 2 // N)
        self.assertGreaterEqual(t["detected R-REVERB1"], minimum_legal_rx)
        self.assertLess(t["detected R-REVERB1"] - minimum_legal_rx, 16)
        self.assertEqual(t["C-REVERB1"] - t["detected R-REVERB1"], 512)
        minimum_legal_rx = t["C-REVERB1"] + (3151 * 2 // N)
        self.assertGreaterEqual(t["detected C-REVERB1"], minimum_legal_rx)
        self.assertLess(t["detected C-REVERB1"] - minimum_legal_rx, 16)
        self.assertEqual(t["C-PILOT2"] - t["C-REVERB1"], 512)
        self.assertEqual(t["C-ECT boundary"] - t["C-PILOT2"], 3072)
        self.assertEqual(t["R-QUIET3"] - t["R-REVERB1"], 4096)
        # The upstream path loses 11.4 dB, so no cut-back is needed.
        self.assertAlmostEqual(m.upstream_dbm, 9.14 + 20 * math.log10(0.27), delta=0.1)
        self.assertEqual(m.n_pcb, 0)
        self.assertAlmostEqual(m.downstream_psd, -40 + 20 * math.log10(0.42), delta=0.2)
