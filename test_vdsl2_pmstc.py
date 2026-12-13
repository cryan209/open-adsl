import random
import unittest

import gdmt_data
import phy
import vdsl2_pmstc as V

PROFILE = phy.g993_2("17a")
FS = V.data_symbol_rate(PROFILE)


def source(seed=1):
    rng = random.Random(seed)
    sent = bytearray()

    def take(n):
        data = bytes(rng.getrandbits(8) for _ in range(n))
        sent.extend(data)
        return data
    return take, sent


class ParameterTests(unittest.TestCase):
    path = V.Path(b=(238, 0), r=16, m=1, t=4, g=1, f=8, l=26202, d=8)

    def test_symbol_rate(self):
        self.assertEqual(FS, 4000 * V.Fraction(256, 257))          # 10.4.4, m = 5.

    def test_table_9_8_derived_parameters(self):
        p = self.path
        self.assertEqual(p.nfec, 1 * (1 + 238) + 16)
        # TDR above TDR0, so Q-hat = 17000: PERB = 1020 x floor(17000 / 1020).
        self.assertEqual(p.perb(FS), 16320)
        self.assertEqual((p.u(FS), p.seq(FS)), (16, 16))
        self.assertAlmostEqual(float(p.overhead_rate(FS)), 26202 / (4 * 2040) * 8 * float(FS))
        self.assertAlmostEqual(float(p.msg_rate(FS)), float(p.overhead_rate(FS)) * 10 / 16)
        self.assertAlmostEqual(float(p.net_rate(FS)),
                               (239 - 1 / 4) * 8 * float(FS) * 26202 / 2040)
        self.assertEqual(p.codewords_per_symbol, 13)
        self.assertEqual(p.problems(PROFILE), [])

    def test_q_hat_scales_below_tdr0(self):
        p = V.Path(b=(237, 0), r=16, m=1, t=2, g=4, f=1, l=1000, d=1)
        q = 17000 * 1000 * FS / V.TDR0
        self.assertEqual(p.perb(FS), 510 * (q // 510))

    def test_overhead_octets_per_mdf(self):
        p = V.Path(b=(200, 0), r=16, m=1, t=4, g=10, f=1, l=4000, d=1)
        self.assertEqual([p.overhead(i) for i in range(1, 5)], [3, 3, 2, 2])   # Sum Gp.

    def test_violations(self):
        def problems(**changes):
            fields = dict(b=(238, 0), r=16, m=1, t=4, g=1, f=8, l=26202, d=8)
            fields.update(changes)
            return " ".join(V.Path(**fields).problems(PROFILE))
        self.assertIn("co-prime", problems(d=5))                     # I = 255 = 3 x 5 x 17.
        self.assertIn("outside 1..3072", problems(d=3073))           # Dmax for 17a.
        self.assertIn("Rule 2", problems(t=1, g=8, b=(231, 0)))
        self.assertIn("Mp", problems(m=3, t=3))
        self.assertIn("1/S", problems(l=200000))
        self.assertIn("NFEC", problems(b=(10, 0)))
        self.assertIn("no room", problems(t=64, g=1))                # SEQ = 1.
        self.assertIn("msg = ", problems(t=1, g=1))                  # 372 kbit/s.

    def test_inp_and_delay(self):
        p = V.Path(b=(238, 0), r=16, m=1, t=4, g=1, f=8, l=26202, d=64)
        self.assertEqual(p.inp, V.Fraction(8 * 64 * 8, 26202))        # 9.6, q = 1.
        self.assertAlmostEqual(float(p.delay_ms(FS)),
                               2040 / 26202 * 63 / float(FS) * (1 - 1 / 255) * 1000)

    def test_choose(self):
        for l, direction in ((26202, "down"), (12265, "up"), (871, "up")):
            p = V.choose(l, PROFILE, direction=direction)
            self.assertEqual(p.problems(PROFILE, direction=direction), [])
            self.assertLess(abs(p.msg_rate(FS) - 64000), 4000)


class InterleaverTests(unittest.TestCase):
    def test_delay_rule(self):
        block, depth = 5, 3
        tx = V.Interleaver(block, depth)
        out = tx.push(bytes(range(1, 101)))
        for n in range(100):
            m = n + (depth - 1) * (n % block)
            if m < 100:
                self.assertEqual(out[m], n + 1)

    def test_round_trip_and_total_delay(self):
        tx, rx = V.Interleaver(255, 64), V.Deinterleaver(255, 64)
        data = bytes(random.Random(4).getrandbits(8) for _ in range(40000))
        got = rx.push(tx.push(data))
        self.assertEqual(got, data[:len(got)])
        # Bytes leave in order, so the lag is the largest delay, (D - 1)(I - 1),
        # less at most one block.
        self.assertTrue(63 * 254 - 254 <= len(data) - len(got) <= 63 * 254)


class FramingTests(unittest.TestCase):
    def test_oh_frame_type_1(self):
        p = V.Path(b=(230, 0), r=0, m=1, t=2, g=6, f=3, l=8 * 236 * 4, d=1)
        take, _ = source()
        tx = V.Transmitter(p, PROFILE, {0: take})
        tx.scrambler = lambda data: data
        seq = tx.seq
        oh, frames = bytearray(), []
        for _ in range(4 * seq):
            mdf = tx.mux_data_frame()
            frames.append(mdf)
            oh += mdf[:p.overhead((len(frames) - 1) % p.t + 1)]
        self.assertEqual(oh[:6], bytes([0, 0xAC, 0xFF, 0xFF, 0xFF, 0xFF]))
        self.assertEqual(oh[6:seq], bytes([0x7E]) * (seq - 6))
        self.assertEqual([oh[k * seq + 1] for k in range(4)], [0xAC, 0x3C, 0x3C, 0xAC])
        # The CRC of OH frame 2 covers frame 1's MDFs except its CRC octet.
        per_frame = seq // p.g * p.t
        self.assertEqual(oh[seq], gdmt_data.crc8(b"".join(frames[:per_frame])[1:]))

    def test_transport_crc_and_eoc(self):
        p = V.choose(5000, PROFILE, direction="up", d=16)
        take, sent = source()
        got = bytearray()
        tx = V.Transmitter(p, PROFILE, {0: take})
        rx = V.Receiver(p, PROFILE, {0: got.extend})
        tx.overhead.send(b"\x41\x01", priority="high")
        tx.overhead.send(b"inventory", priority="low", response=True)
        tx.overhead.indicators = V.indicators(rdi=True)
        for _ in range(400):
            rx.symbol(tx.symbol())
        self.assertGreater(len(got), 100000)
        self.assertEqual(bytes(got), bytes(sent[:len(got)]))
        self.assertGreater(rx.report.crc_checked, 5)
        self.assertEqual((rx.report.crc_errors, rx.report.sync_errors), (0, 0))
        self.assertEqual(rx.messages, [("high", False, b"\x41\x01"), ("low", True, b"inventory")])
        self.assertEqual(V.read_indicators(rx.indicators), {"los": False, "rdi": True, "lpr": False})

    def test_burst_is_corrected_and_crc_catches_damage(self):
        p = V.Path(b=(238, 0), r=16, m=1, t=4, g=4, f=4, l=8000, d=16)
        for burst, corrupt in ((100, False), (2000, True)):
            take, sent = source(2)
            got = bytearray()
            tx = V.Transmitter(p, PROFILE, {0: take})
            rx = V.Receiver(p, PROFILE, {0: got.extend})
            for i in range(200):
                bits = tx.symbol()
                if i == 60:
                    bits ^= (1 << burst) - 1
                rx.symbol(bits)
            if corrupt:
                self.assertGreater(rx.report.uncorrectable, 0)
                self.assertGreater(rx.report.crc_errors, 0)
            else:
                self.assertGreater(rx.report.corrected, 0)
                self.assertEqual((rx.report.uncorrectable, rx.report.crc_errors), (0, 0))
                self.assertEqual(bytes(got), bytes(sent[:len(got)]))


if __name__ == "__main__":
    unittest.main()
