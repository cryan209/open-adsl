"""Clear EOC: G.992.1 9.1 / 9.2.3.4 and the G.997.1 6.3 data link."""
import unittest

import clear_eoc
import oam
from ghs import fcs
from ghs_negotiation import AnnexA, select


class FrameTests(unittest.TestCase):
    def test_structure_and_fcs(self):
        f = clear_eoc.frame(b"\x01\x02")
        self.assertEqual(f[:3], b"\x7e\xff\x03")
        self.assertEqual(f[-1], 0x7E)
        body = f[1:-1]
        # 6.3.4: a good frame leaves the receiver CRC register at F0B8.
        reg = 0xFFFF
        for octet in body:
            reg ^= octet
            for _ in range(8):
                reg = (reg >> 1) ^ (0x8408 if reg & 1 else 0)
        self.assertEqual(reg, 0xF0B8)
        self.assertEqual(int.from_bytes(body[-2:], "little"), fcs(body[:-2]))

    def test_octet_transparency(self):
        f = clear_eoc.frame(b"\x7e\x7d")
        self.assertIn(b"\x7d\x5e\x7d\x5d", f)
        self.assertEqual(f.count(0x7E), 2)               # Only the flags.
        self.assertEqual(clear_eoc.Receiver().push(f).frames, [b"\x7e\x7d"])

    def test_time_fill_and_back_to_back_frames(self):
        wire = b"\x7e" * 5 + clear_eoc.frame(b"a") + clear_eoc.frame(b"bc") + b"\x7e" * 3
        rx = clear_eoc.Receiver().push(wire)
        self.assertEqual(rx.frames, [b"a", b"bc"])
        self.assertEqual(rx.counts["valid"], 2)

    def test_invalid_frames_are_discarded(self):
        rx = clear_eoc.Receiver()
        rx.push(b"\x7e\xff\x03\x01\x7e")                  # Under 4 octets.
        rx.push(b"\x7e\xff\x03\x01\x7d\x7e")              # Escape then flag: abort.
        rx.push(b"\x7e\xff\x03\x7d\x41\x00\x00\x7e")      # Escape other than 5E/5D.
        bad = bytearray(clear_eoc.frame(b"xyz"))
        bad[4] ^= 1
        rx.push(bytes(bad))
        # A closing flag may open the next frame, so junk after it is a frame
        # of its own that fails its FCS (no inter-octet fill, 6.3.7).
        rx.push(b"junk before a flag" + clear_eoc.frame(b"ok"))
        self.assertEqual(rx.frames, [b"ok"])
        self.assertEqual({k: v for k, v in rx.counts.items() if v},
                         {"short": 1, "abort": 1, "escape": 1, "fcs": 2, "valid": 1})

    def test_limits_and_snmp(self):
        clear_eoc.frame(bytes(510))
        with self.assertRaises(ValueError):
            clear_eoc.frame(bytes(511))
        self.assertEqual(clear_eoc.snmp(b"\x30\x00")[:2], b"\x81\x4c")
        with self.assertRaises(ValueError):
            clear_eoc.snmp(bytes(509))


class AutonomousTests(unittest.TestCase):
    def test_atu_r_sends_autonomous_data(self):
        """9.2.3.4: address 11 (ATU-C), data, parity 1, autonomous."""
        slave = oam.EocSlave({})
        slave.autonomous_tx.extend(b"\x42")
        m = slave.next()
        self.assertEqual((m.address, m.opcode, m.odd, m.protocol, m.info),
                         (oam.ATU_C, False, True, False, 0x42))
        master = oam.EocMaster()
        master.slot(m)
        self.assertEqual(bytes(master.autonomous), b"\x42")
        self.assertEqual(master.outstanding, 0)            # No effect on the protocol.

    def test_negotiation_needs_both_ends(self):
        base = AnnexA.R_ACK1 | AnnexA.R_ACK2 | AnnexA.ATM
        self.assertTrue(select(base | AnnexA.EOC_CLEAR, base | AnnexA.EOC_CLEAR) & AnnexA.EOC_CLEAR)
        self.assertFalse(select(base | AnnexA.EOC_CLEAR, base) & AnnexA.EOC_CLEAR)


class ShowtimeTests(unittest.TestCase):
    SUPERFRAMES = 12

    @classmethod
    def setUpClass(cls):
        from gdmt_init import Profile, initialize
        cls.down = (clear_eoc.snmp(b"\x30\x26get \x7e\x7d" + bytes(range(40))), b"hello")
        cls.up = (b"short", bytes(300))      # The long frame is still in flight at the end.
        cls.result = initialize(
            AnnexA.R_ACK2 | AnnexA.ATM | AnnexA.EOC_CLEAR, noise=0.005,
            profile=Profile(showtime_superframes=cls.SUPERFRAMES,
                            c_clear_eoc=cls.down, r_clear_eoc=cls.up))
        cls.plain = initialize(noise=0.005, profile=Profile(showtime_superframes=2,
                                                            c_clear_eoc=cls.down))

    def test_frames_cross_in_both_directions(self):
        self.assertEqual(self.result.oam["R"]["clear_eoc"]["frames"], list(self.down))
        self.assertEqual(self.result.oam["C"]["clear_eoc"]["frames"], [b"short"])
        self.assertEqual(self.result.oam["C"]["clear_eoc"]["counts"]["fcs"], 0)

    def test_rate_meets_g997_1(self):
        """G.997.1 6.1 item 5: at least 4 kbit/s. Framing structure 3 gives
        alternate EOC pairs to AOC (7.4.3), so about 7.5 of 9.2.3.4's 15."""
        queued = sum(len(clear_eoc.frame(f)) for f in self.up)
        sent = queued - self.result.oam["R"]["clear_eoc"]["queued"]
        rate = sent * 8 / (self.SUPERFRAMES * 0.017)
        self.assertGreater(rate, 4000)
        self.assertAlmostEqual(rate, 7500, delta=500)

    def test_off_unless_negotiated(self):
        self.assertNotIn("clear_eoc", self.plain.oam["R"])


if __name__ == "__main__":
    unittest.main()
