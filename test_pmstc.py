from dataclasses import replace
from fractions import Fraction
import random
import unittest

import gdmt_data
import pmstc


def source(seed, log=None):
    rng = random.Random(seed)

    def take(n):
        data = bytes(rng.getrandbits(8) for _ in range(n))
        if log is not None:
            log.extend(data)
        return data
    return take


def run(config, symbols, *, faults=None, seed=3):
    """Send bearer data through a transmitter and receiver; return logs."""
    bearers = max(len(p.b) for p in config.paths if p)
    sent = {n: bytearray() for n in range(bearers)}
    got = {n: bytearray() for n in range(bearers)}
    tx = pmstc.Transmitter(config, {n: source(seed + n, sent[n]) for n in sent})
    rx = pmstc.Receiver(config, {n: got[n].extend for n in got})
    for i in range(symbols):
        value = tx.symbol()
        if faults and i in faults:
            value ^= faults[i]
        rx.symbol(value)
    return tx, rx, sent, got


# One path, one bearer, as a 24 Mbit/s downstream (L = 6424) would choose.
DOWN = pmstc.Config((pmstc.Path(b=(238,), m=1, t=11, r=16, d=16, l=6424),), msglp=0, msgc=12)
UP = pmstc.Config((pmstc.Path(b=(118,), m=2, t=1, r=16, d=8, l=375),), msglp=0, msgc=17)


class ParameterTests(unittest.TestCase):
    def test_derived_values(self):
        p = DOWN.paths[0]
        self.assertEqual((p.k, p.nfec), (239, 255))
        self.assertEqual(p.s, Fraction(8 * 255, 6424))
        self.assertEqual(DOWN.seq(0), 12 + 6)                # Table 7-14, last case.
        self.assertEqual(DOWN.period_ms(0), 11 * p.s * 18 / 4)
        self.assertEqual(DOWN.problems("down", 512, msg_min=6000), [])
        self.assertEqual(UP.problems("up", 32, msg_min=6000), [])

    def test_overhead_structure_cases(self):
        # Table 7-14: path 1 is the lowest-delay path, path 0 carries messages.
        fast = pmstc.Path(b=(0, 40), m=1, t=1, r=0, d=1, l=400)
        slow = pmstc.Path(b=(100, 0), m=1, t=1, r=16, d=8, l=800)
        config = pmstc.Config((slow, fast), msglp=0, msgc=4)
        self.assertEqual(config.lowest, 1)
        self.assertEqual(config.structure(0), ["crc", "reserved"] + ["msg"] * 4)
        self.assertEqual(config.structure(1), ["crc", "ind0", "ind1", "ind2", "ind3", "reserved"])
        self.assertEqual((config.seq(0), config.seq(1)), (4 + 2, 6))
        both = pmstc.Config((fast, replace(slow, d=1)), msglp=1, msgc=4)
        self.assertEqual(both.lowest, 0)
        self.assertEqual((both.seq(0), both.seq(1)), (2 + 4, 4 + 2))

    def test_table_7_8_violations(self):
        def problems(path, direction="down", **kw):
            return pmstc.Config((path,), 0, kw.pop("msgc", 12)).problems(direction, 512, **kw)
        good = DOWN.paths[0]
        self.assertTrue(any("Mp" in x for x in problems(replace(good, m=3))))
        self.assertTrue(any("Dp" in x for x in problems(replace(good, r=0))))
        self.assertTrue(any("Rp" in x for x in problems(replace(good, r=5))))
        self.assertTrue(any("1778" in x for x in problems(replace(UP.paths[0], d=16), "up")))
        self.assertTrue(any("period" in x for x in problems(replace(good, t=40))))
        self.assertTrue(any("co-prime" in x for x in problems(replace(good, b=(9,), d=96))))
        two = pmstc.Config((good, replace(good, b=(5,))), 0, 12)
        self.assertTrue(any("more than one path" in x for x in two.problems("down", 512)))

    def test_choose_finds_a_valid_configuration(self):
        for direction, nsc, l, d in (("down", 512, 6424, 16), ("down", 512, 690, 64),
                                     ("up", 32, 375, 8), ("up", 32, 120, 4)):
            config = pmstc.choose(l, direction, nsc, d=d)
            self.assertEqual(config.problems(direction, nsc, msg_min=6000), [], (direction, l))
            self.assertEqual(config.paths[0].l, l)


class StructureTests(unittest.TestCase):
    def test_table_7_13_interleaving_example(self):
        # NFEC = 5, D = 2: B0j B3j-1 B1j B4j-1 B2j, then B0j+1 B3j B1j+1 B4j B2j+1.
        tx = gdmt_data.Interleaver(5, 2)
        tx.push(b"\xa0\xa1\xa2\xa3\xa4")                       # Frame j-1.
        self.assertEqual(tx.push(b"\xb0\xb1\xb2\xb3\xb4"), b"\xb0\xa3\xb1\xa4\xb2")
        self.assertEqual(tx.push(b"\xc0\xc1\xc2\xc3\xc4"), b"\xc0\xb3\xc1\xb4\xc2")

    def test_optional_depth_is_co_prime_without_dummy(self):
        tx, rx = gdmt_data.Interleaver(10, 511), gdmt_data.Deinterleaver(10, 511)
        words = [bytes((i + j) & 0xFF for j in range(10)) for i in range(0, 6000, 10)]
        line = b"".join(tx.push(w) for w in words)
        self.assertEqual(len(line), 10 * len(words))           # No dummy octet.
        got = rx.push(line)
        self.assertEqual(got, words[:len(got)])
        self.assertGreater(len(got), 0)
        with self.assertRaises(ValueError):
            gdmt_data.Interleaver(14, 96)

    def test_indicator_and_mdlc_fields(self):
        self.assertEqual(pmstc.indicators(), b"\xff\xff\xff\xff")
        self.assertEqual(pmstc.indicators(los=True, lpr=True, ntr=0x81), b"\x81\x5f\xff\xff")
        frame = pmstc.mdlc(b"\x11\x22", priority=2, response=True, toggle=1)
        # 7.8.2.4.1: address 2 LSBs = priority - 1; control bit 1 = response, bit 0 = toggle.
        self.assertEqual(frame[:3], b"\x7e\x01\x03")
        rx = pmstc.MdlcReceiver().push(frame)
        self.assertEqual(rx.frames, [(2, True, 1, b"\x11\x22")])
        bad = pmstc.MdlcReceiver().push(pmstc.mdlc(b"\x11", priority=1).replace(b"\x7e\x00", b"\x7e\x03"))
        self.assertEqual(bad.frames, [])

    def test_frame_multiplexing_takes_path_3_first(self):
        fast = pmstc.Path(b=(0, 40), m=1, t=1, r=0, d=1, l=400)
        slow = pmstc.Path(b=(100, 0), m=1, t=1, r=16, d=8, l=800)
        tx = pmstc.Transmitter(pmstc.Config((slow, fast), 0, 4), {})
        tx.paths[0].take = lambda: 0b10
        tx.paths[1].take = lambda: 0b01
        self.assertEqual(tx.symbol(), 0b01 | 0b10 << 400)


class TransportTests(unittest.TestCase):
    def test_single_path_delivers_bearer_overhead_and_messages(self):
        tx = pmstc.Transmitter(DOWN, {0: source(1)})
        tx.overhead.indicators = pmstc.indicators(rdi=True, tib=0x7F)
        tx.overhead.send(b"\x41\x01status", priority=3)
        sent, got = bytearray(), bytearray()
        tx.paths[0].bearers = {0: source(1, sent)}
        rx = pmstc.Receiver(DOWN, {0: got.extend})
        for _ in range(150):
            rx.symbol(tx.symbol())
        self.assertGreater(len(got), 100000)
        self.assertEqual(bytes(got), bytes(sent[:len(got)]))
        report = rx.reports[0]
        self.assertGreater(report.crc_checked, 1)
        self.assertEqual((report.crc_errors, report.corrected, report.uncorrectable), (0, 0, 0))
        self.assertEqual(rx.indicators, {"ntr": 255, "los": False, "rdi": True, "lpr": False,
                                         "tib": 0x7F})
        self.assertEqual(rx.messages, [(3, False, 0, b"\x41\x01status")])

    def test_net_rate_matches_delivered_bearer_octets(self):
        # Tp > 1 adds an extra bearer octet to every MDF without a sync octet.
        for config in (DOWN, UP):
            tx, _, sent, _ = run(config, 0)
            path = config.paths[0]
            frames = path.t * config.seq(0) * 4           # Whole overhead repetitions.
            for _ in range(frames // path.m):
                tx.paths[0].fec_frame()
            bits_per_frame = 8 * path.nfec
            expected = path.net_rate() / 4000 * bits_per_frame * (frames // path.m) / path.l
            self.assertEqual(8 * len(sent[0]), expected)

    def test_two_latency_paths_two_bearers(self):
        fast = pmstc.Path(b=(0, 30), m=1, t=1, r=0, d=1, l=496)
        slow = pmstc.Path(b=(120, 0), m=2, t=2, r=8, d=4, l=1600)
        config = pmstc.Config((slow, fast), msglp=0, msgc=3)
        _, rx, sent, got = run(config, 200)
        for n in (0, 1):
            self.assertGreater(len(got[n]), 1000)
            self.assertEqual(got[n], sent[n][:len(got[n])])
        self.assertEqual(sum(r.crc_errors for r in rx.reports.values()), 0)

    def test_interleaved_rs_corrects_a_burst(self):
        # A 16-octet burst on the line spreads over codewords that each fix 8.
        burst = (1 << 128) - 1
        _, rx, sent, got = run(UP, 120, faults={40: burst})
        report = rx.reports[0]
        self.assertGreater(report.corrected, 8)
        self.assertEqual((report.uncorrectable, report.crc_errors), (0, 0))
        self.assertEqual(got[0], sent[0][:len(got[0])])

    def test_crc_flags_uncorrected_errors(self):
        plain = pmstc.Config((pmstc.Path(b=(60,), m=1, t=4, r=0, d=1, l=440),), msglp=0, msgc=10)
        self.assertEqual(plain.problems("up", 32), [])
        _, rx, sent, got = run(plain, 200, faults={50: 1 << 100, 120: 1 << 7})
        self.assertEqual(rx.reports[0].crc_errors, 2)
        self.assertNotEqual(got[0], sent[0][:len(got[0])])


if __name__ == "__main__":
    unittest.main()
