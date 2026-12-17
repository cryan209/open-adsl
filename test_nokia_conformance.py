"""The Nokia spec audit: each rule passes spec-built input and catches its violation.

Synthetic messages come from the bench's own encoders, so the audit's
independent CRC, field and PRU code is checked against a second
implementation. The ROM test pins every verdict for the 2230 firmware.
"""
from importlib.util import find_spec
import os
from pathlib import Path
from random import Random
import unittest

import bitloading
import gdmt_messages as gm
import ghs_negotiation as g
from gdmt_init import Profile
from gdmt_training import pru as bench_pru, r_reverb_bins
from tools.nokia import conformance as c

ROM_DIR = os.environ.get("NOKIA_ROM_DIR")


def verdicts(findings):
    return {f.rule: f.verdict for f in findings}


def deviations(findings):
    return sorted(f.rule for f in findings if f.verdict != c.CONFORMS)


def to_bytes(bits):
    return gm.bits_to_bytes(bits)


def bl_sites(image, target, end=0x40000):
    """Addresses of the Thumb BL instructions in image[:end] that call target."""
    from struct import unpack_from
    sites = []
    for at in range(0, end, 2):
        hi, lo = unpack_from("<HH", image, at)
        if hi >> 11 != 0x1E or lo >> 11 != 0x1F:
            continue
        offset = (hi & 0x7FF) << 12 | (lo & 0x7FF) << 1
        if offset & 0x400000:
            offset -= 0x800000
        if at + 4 + offset == target:
            sites.append(at)
    return sites


def r1_constants(image, site):
    """The movs r1, #n values that reach the BL at site, directly or by an
    unconditional branch (movs r1, #2; b bl; ...; movs r1, #4; bl)."""
    from struct import unpack_from

    def before(at):
        for back in range(at - 2, at - 8, -2):
            word = unpack_from("<H", image, back)[0]
            if word >> 8 == 0x21:           # movs r1, #imm
                return {word & 0xFF}
            if word >> 11 == 0x1C:          # b: fallthrough ends here
                return set()
        return set()

    values = before(site)
    for at in range(max(0, site - 0x40), site, 2):
        word = unpack_from("<H", image, at)[0]
        if word >> 11 == 0x1C:
            offset = (word & 0x7FF) << 1
            if offset & 0x800:
                offset -= 0x1000
            if at + 4 + offset == site:
                values |= before(at)
    return values


class Peer:
    """A conformant simulated ATU-C's messages, encoded by the bench."""

    def __init__(self, n_down_max=15, margin=6):
        options = Profile().c_rates1
        self.c_rates1 = gm.encode_c_rates(options)
        self.options = options
        c_msg1 = gm.C_MSG1.encode(margin=margin, trellis=1, framing=3, psd=2, max_bits=n_down_max)
        c_msg_ra = gm.C_MSG_RA.encode(margin=margin, min_margin=0, max_margin=31)
        up = [bitloading.Entry(0, 0)] * 6 + [bitloading.Entry(4, 512)] * 23 + [bitloading.Entry(0, 0)] * 2
        c_bg = bitloading.encode("c", up)
        self.messages1 = to_bytes(gm.prefixed(self.c_rates1) + gm.with_crc(c_msg1))
        self.messages_ra = to_bytes(gm.with_crc(gm.bytes_to_bits(gm.encode_c_rates(options, extended=True)))
                                    + gm.with_crc(c_msg_ra))
        self.final = to_bytes(gm.with_crc(gm.C_MSG2.encode(attenuation=10, margin=6, bmax=100))
                              + gm.with_crc(gm.bits_of(gm.select_pattern(1, 1), 8))
                              + gm.with_crc(gm.bytes_to_bits(c_bg)))

    def parsed(self):
        return c.peer_messages(self.messages1, self.messages_ra, self.final)


def rates1(peer, **fields):
    msg1 = dict(trellis=1, half_s=1, dual_down=1, dual_up=1, framing=3, max_bits=14)
    msg1.update(fields)
    return to_bytes(gm.prefixed(gm.encode_r_rates1(peer.options)) + gm.with_crc(gm.R_MSG1.encode(**msg1)))


def flip(data, bit):
    out = bytearray(data)
    out[bit // 8] ^= 1 << bit % 8
    return bytes(out)


def set_message_bit(wire, start, bit, crc_end):
    """Set message bit m_bit (m0 at byte `start`) and recompute the CRC that follows."""
    body = flip(wire[start:crc_end], bit)
    return wire[:start] + body + to_bytes(gm.crc16(gm.bytes_to_bits(body))) + wire[crc_end + 2:]


def rate_ra(k=200, r=16, loaded=200, bmax=None, pattern=0x11, margin=6, **extra):
    bmax = 8 * (k + r) + (loaded + 1) // 2 + 4 if bmax is None else bmax
    msg = gm.R_MSG_RA.encode(r=r, k=k, loaded=loaded, attenuation=20, coding_gain=6,
                             margin=margin, bmax=bmax, **extra)
    return to_bytes(gm.with_crc(msg) + gm.with_crc(gm.bits_of(pattern, 8)))


def rate2(pattern=0x11, margin=9, bmax=2000):
    msg = gm.R_MSG2.encode(attenuation=20, margin=margin, bmax=bmax)
    return to_bytes(gm.with_crc(msg) + gm.with_crc(gm.bits_of(pattern, 8)))


def bits_gains(rows):
    payload = bitloading.encode("r", rows)
    return payload + to_bytes(gm.crc16(gm.bytes_to_bits(payload)))


def down_rows(pilot=None, overrides=()):
    rng = Random(5)
    rows = [bitloading.Entry(0, 0)] * 37 + [
        bitloading.Entry(rng.choice((2, 4, 8, 12)), rng.randrange(420, 640)) for _ in range(38, 256)]
    rows[63] = bitloading.Entry(0, 0)
    for k, entry in overrides:
        rows[k - 1] = entry
    gsync = c.gsync_code([(e.bits, e.gain) for e in rows])
    rows[63] = bitloading.Entry(0, round(gsync) if pilot is None else pilot)
    return rows


class PrimitiveTests(unittest.TestCase):
    def test_crc_matches_the_bench_lfsr(self):
        rng = Random(1)
        for length in (0, 1, 8, 48, 352, 4080):
            bits = [rng.randrange(2) for _ in range(length)]
            self.assertEqual(c.crc16(bits), gm.crc16(bits))

    def test_pru_period_and_bench_agreement(self):
        d = c.pru()
        self.assertEqual(d[63], d[0])
        self.assertEqual(tuple(d), bench_pru())
        self.assertEqual(len({tuple(d[i:i + 6]) for i in range(58)}), 58)

    def test_peer_split_rejects_a_misplaced_crc(self):
        peer = Peer()
        peer.parsed()
        with self.assertRaisesRegex(ValueError, "fails its CRC"):
            c.peer_messages(peer.messages1, flip(peer.messages_ra, 8 * 125), peer.final)


class GdmtReplyTests(unittest.TestCase):
    def setUp(self):
        self.peer = Peer()
        self.parsed = self.peer.parsed()

    def test_rates1_and_msg1(self):
        wire = rates1(self.peer)
        self.assertEqual(deviations(c.check_rates1(wire, self.parsed)), [])
        reserved = set_message_bit(wire, 50, 30, 56)
        self.assertEqual(deviations(c.check_rates1(reserved, self.parsed)), ["R-MSG1 reserved bits zero"])
        ntr_text = set_message_bit(wire, 50, 4, 56)
        self.assertEqual(deviations(c.check_rates1(ntr_text, self.parsed)),
                         ["R-MSG1 bit 4 zero (NTR by the text, reserved by the table)"])
        no_m15 = set_message_bit(wire, 50, 15, 56)
        self.assertEqual(deviations(c.check_rates1(no_m15, self.parsed)), ["R-MSG1 m15 = 1"])
        low = rates1(self.peer, max_bits=7)
        self.assertEqual(deviations(c.check_rates1(low, self.parsed)), ["Nupmax within 8-15"])
        changed = set_message_bit(wire, 4, 8, 48)     # One upstream BI byte differs from C-RATES1.
        self.assertEqual(deviations(c.check_rates1(changed, self.parsed)),
                         ["R-RATES1 copies the C-RATES1 upstream fields"])
        fs = set_message_bit(wire, 4, 8 * 10, 48)     # FS(LS2) of option 1.
        self.assertEqual(deviations(c.check_rates1(fs, self.parsed)),
                         ["R-RATES1 FS(LS2) fields zero", "R-RATES1 copies the C-RATES1 upstream fields"])
        self.assertEqual(deviations(c.check_rates1(flip(wire, 8 * 52), self.parsed)), ["R-CRC2"])
        self.assertEqual(deviations(c.check_rates1(b"\x54" + wire[1:], self.parsed)), ["R-RATES1 prefix"])

    def test_rate_ra(self):
        trellis = True
        self.assertEqual(deviations(c.check_rate_ra(rate_ra(), self.parsed, trellis)), [])
        no_trellis = rate_ra(bmax=8 * 216)
        self.assertEqual(deviations(c.check_rate_ra(no_trellis, self.parsed, False)), [])
        rule = "Bmax = 8(K + R/S) [+ roundup(ncloaded/2) + 4 with trellis]"
        self.assertEqual(deviations(c.check_rate_ra(no_trellis, self.parsed, trellis)), [rule])
        half_s = rate_ra(bmax=8 * (200 + 32) + 104)   # S = 1/2 doubles R/S.
        self.assertEqual(deviations(c.check_rate_ra(half_s, self.parsed, trellis)), [])
        self.assertEqual(deviations(c.check_rate_ra(rate_ra(bmax=1833), self.parsed, trellis)), [rule])
        self.assertEqual(deviations(c.check_rate_ra(rate_ra(pattern=0x33), self.parsed, trellis)),
                         ["R-RATES-RA pattern defined"])
        reserved = set_message_bit(rate_ra(), 0, 60, 10)
        self.assertEqual(deviations(c.check_rate_ra(reserved, self.parsed, trellis)),
                         ["R-MSG-RA reserved bits zero"])
        none = "Margin 0, or 0-3 dB above the requested margin, with no option selected"
        for margin, bad in ((0, False), (9, False), (10, True), (3, True)):
            wire = rate_ra(pattern=0x01, margin=margin)
            self.assertEqual(deviations(c.check_rate_ra(wire, self.parsed, trellis)), [none] if bad else [])
        self.assertEqual(deviations(c.check_rate_ra(flip(rate_ra(), 8 * 13), self.parsed, trellis)),
                         ["R-CRC-RA2"])

    def test_rate2(self):
        self.assertEqual(deviations(c.check_rate2(rate2(), self.parsed)), [])
        self.assertEqual(deviations(c.check_rate2(rate2(pattern=0x01), self.parsed)),
                         ["R-RATES2 pattern defined", "R-RATES2 selects an option C-RATES-RA offered"])
        self.assertEqual(deviations(c.check_rate2(rate2(margin=5), self.parsed)),
                         ["Selected option's margin meets C-MSG-RA"])
        reserved = set_message_bit(rate2(), 0, 13, 4)
        self.assertEqual(deviations(c.check_rate2(reserved, self.parsed)), ["R-MSG2 reserved bits zero"])
        empty = Peer()     # C-RATES-RA with no downstream bytes in any option.
        empty.messages_ra = bytes(120) + to_bytes(gm.crc16([0] * 960)) + empty.messages_ra[122:]
        self.assertEqual(deviations(c.check_rate2(rate2(), empty.parsed())),
                         ["R-RATES2 selects an option C-RATES-RA offered"])

    def test_bits_and_gains(self):
        check = lambda rows, bmax=None: deviations(c.check_bits_gains(bits_gains(rows), self.parsed, bmax))
        self.assertEqual(check(down_rows()), [])
        total = sum(e.bits for e in down_rows())
        self.assertEqual(check(down_rows(), total), [])
        self.assertEqual(check(down_rows(), total - 1), ["Sum of bi within R-MSG2 Bmax"])
        gsync = round(c.gsync_code([(e.bits, e.gain) for e in down_rows()]))
        self.assertEqual(check(down_rows(pilot=gsync - 1)), ["Pilot g64 = gsync (RMS of loaded gi)"])
        self.assertEqual(check(down_rows(pilot=512 if gsync != 512 else 511)),
                         ["Pilot g64 = gsync (RMS of loaded gi)"])
        one_bit = down_rows(overrides=[(100, bitloading.Entry(1, 512))])
        self.assertEqual(check(one_bit), ["bi is 0 or 2..Ndownmax"])
        rows = down_rows()
        rows[63] = bitloading.Entry(2, rows[63].gain)
        self.assertIn("Pilot b64 = 0", check(rows))
        low_gain = down_rows(overrides=[(100, bitloading.Entry(4, c.G_MIN - 1))])
        self.assertIn("gi is 0 or in 0.19-1.33", check(low_gain))
        monitored = down_rows(overrides=[(30, bitloading.Entry(0, 50))])
        self.assertEqual(check(monitored), ["gi is 0 or in 0.19-1.33"])
        self.assertEqual(check(down_rows(overrides=[(30, bitloading.Entry(0, c.G_MIN))])), [])
        spread = down_rows(overrides=[(100, bitloading.Entry(4, c.G_MIN))])
        self.assertIn("Loaded gi within 2.5 dB of gsync", check(spread))
        self.assertEqual(c.check_bits_gains(bits_gains(spread), self.parsed)[-1].level, "should")
        tight = Peer(n_down_max=11).parsed()
        self.assertEqual(deviations(c.check_bits_gains(bits_gains(down_rows()), tight)),
                         ["bi is 0 or 2..Ndownmax"])
        self.assertEqual(deviations(c.check_bits_gains(flip(bits_gains(down_rows()), 8 * 510), self.parsed)),
                         ["R-CRC5"])

    def test_reverb(self):
        bins = r_reverb_bins()
        self.assertEqual(deviations(c.check_reverb(c.pru()[:63], bins)), [])
        wrong = dict(bins)
        wrong[12] = -wrong[12].conjugate()
        self.assertEqual(deviations(c.check_reverb(c.pru()[:63], wrong)),
                         ["R-REVERB1 4-QAM points follow the PRU"])
        gap = {k: v for k, v in bins.items() if k != 20}
        self.assertEqual(deviations(c.check_reverb(c.pru()[:63], gap)),
                         ["R-REVERB1 sends every carrier from its first to 31"])
        scaled = {k: 2 * v for k, v in bins.items()}
        self.assertIn("No gain scaling in R-REVERB1", deviations(c.check_reverb(c.pru()[:63], scaled)))
        self.assertEqual(deviations(c.check_reverb([1 - b for b in c.pru()[:63]], bins)),
                         ["Firmware PRU equals (A-5)/(A-6)"])

    def test_upstream_runtime(self):
        coefficients = [0] * 7 + [1000] * 23 + [0] * 226
        self.assertEqual(deviations(c.check_upstream_runtime(self.parsed, coefficients)), [])
        short = [0] * 7 + [1000] * 20 + [0] * 229
        self.assertEqual(deviations(c.check_upstream_runtime(self.parsed, short)),
                         ["Every C-B&G carrier with bits gets a transmit coefficient"])

    def test_wide_upstream(self):
        trained = range(7, 32)
        wide = [(k, 14 if k >= 7 else 0) for k in range(1, 32)]
        narrow = [(k, b) for k, b in wide if b and k <= 29]
        verdict = lambda *args, **kw: c.check_wide_upstream(trained, *args, **kw)[0]
        self.assertEqual(verdict(wide, narrow).verdict, c.DEVIATES)
        self.assertEqual(verdict(wide, narrow).detail,
                         "C-B&G loads 30 (14 bits), 31 (14 bits); the firmware accepted it but "
                         "maps only 7-29: 322 of 350 bits per symbol")
        self.assertEqual(verdict(wide, [(k, b) for k, b in wide if b]).verdict, c.CONFORMS)
        self.assertEqual(verdict(narrow, narrow).verdict, c.UNVERIFIED)
        wrong_bits = [(k, 13 if k == 12 else b) for k, b in wide if b]
        self.assertEqual(verdict(wide, wrong_bits).verdict, c.DEVIATES)
        rejected = verdict((), rejected="Nokia rejected final training: Invalid")
        self.assertEqual((rejected.verdict, rejected.detail),
                         (c.DEVIATES, "firmware rejected C-B&G: Nokia rejected final training: Invalid"))
        self.assertEqual(c.map_rows([0x3807, 0x0401, 0x340A, 0x8420, 0xFC00]), [(7, 14), (10, 13)])


class GhsTests(unittest.TestCase):
    A = g.AnnexA

    def session(self, clr=None, ms=None, cl=None):
        clr = clr or g.encode_modes(g.Message.CLR, {"A": self.A.R_ACK2 | self.A.ATM})
        cl = cl or g.encode_modes(g.Message.CL, {"A": g.DEFAULT_CAPABILITIES})
        ms = ms if ms is not None else g.encode(g.Message.MS, self.A.R_ACK2 | self.A.ATM)
        return [("nokia", clr), ("bench", cl), ("nokia", bytes([0x10, 1])), ("nokia", ms),
                ("bench", bytes([0x10, 1]))]

    def test_bench_encoded_session_conforms(self):
        self.assertEqual(deviations(c.check_ghs(self.session())), [])

    def test_empty_ms_clears_ns_bit_and_tables(self):
        empty = g.encode(g.Message.MS)
        self.assertEqual(empty.hex(), "000180808080")
        rule = "MS without a common mode clears the NS bit and Tables 10-11"
        self.assertEqual(verdicts(c.check_ghs(self.session(ms=empty)))[rule], c.CONFORMS)
        ns_bit = bytes.fromhex("0001c080808001060f0000000000")
        self.assertIn(rule, deviations(c.check_ghs(self.session(ms=ns_bit))))

    def test_ms_beyond_the_common_capabilities(self):
        stm = g.encode(g.Message.MS, self.A.R_ACK2 | self.A.STM)
        self.assertEqual(deviations(c.check_ghs(self.session(ms=stm))),
                         ["MS uses only code points in both CLR and CL"])

    def test_structure_and_reserved_points(self):
        clr = g.encode_modes(g.Message.CLR, {"A": self.A.R_ACK2 | self.A.ATM})
        undelimited = clr[:-1] + bytes([clr[-1] & 0x3F])
        self.assertIn("parse " + undelimited.hex(), deviations(c.check_ghs(self.session(clr=undelimited))))
        trailing = clr + b"\x00"
        self.assertIn("parse " + trailing.hex(), deviations(c.check_ghs(self.session(clr=trailing))))
        reserved = clr[:-1] + bytes([clr[-1] | 0x04])     # Table 11-a bit 3.
        self.assertEqual(deviations(c.check_ghs(self.session(clr=reserved))), ["CLR reserved code points zero"])
        no_silent = clr[:12] + bytes([0x80]) + clr[13:]
        self.assertEqual(deviations(c.check_ghs(self.session(clr=no_silent))), ["CLR silent period bit set"])
        g9971 = clr[:12] + bytes([0x8C]) + clr[13:]
        self.assertEqual(deviations(c.check_ghs(self.session(clr=g9971))), ["CLR G.997.1 bit zero"])
        bad_vendor = clr[:2] + bytes([0x00, 0x01]) + clr[4:]   # Table 7 Note 1.
        self.assertEqual(deviations(c.check_ghs(self.session(clr=bad_vendor))), ["CLR vendor ID country code"])
        self.assertEqual(deviations(c.check_ghs(self.session(clr=bytes([0x03, 2]) + clr[2:]))),
                         ["Message types and revision 1"])

    def test_non_standard_block(self):
        clr = bytes.fromhex("03010000000000000000c0808489d2ca010e0f00414c434281890103c00103c0")
        self.assertEqual(deviations(c.check_ghs(self.session(clr=clr))), [])
        bad_country = clr.replace(bytes.fromhex("0f00414c"), bytes.fromhex("0f01414c"))
        self.assertEqual(deviations(c.check_ghs(self.session(clr=bad_country))),
                         ["CLR NS block country code"])
        missing = clr[:16]
        self.assertTrue(any(r.startswith("parse") for r in deviations(c.check_ghs(self.session(clr=missing)))))

    def test_ms_spectrum_and_transactions(self):
        # Annex A NPar(2) 0x12, SPar(2) spectrum upstream, then its two NPar(3) octets.
        spectrum = bytes.fromhex("00018080808152420041")
        self.assertIn("MS carries no spectrum information", deviations(c.check_ghs(self.session(ms=spectrum))))
        trace = self.session()
        self.assertEqual(deviations(c.check_ghs(trace[:2] + trace[3:])),
                         ["Transactions C then A initiated by the HSTU-R"])


@unittest.skipUnless(ROM_DIR and find_spec("unicorn"), "requires archived fixtures and Unicorn")
class MessageFieldTests(unittest.TestCase):
    """Direct calls into R-MSG1 and R-MSG-RA field code of the 2230 firmware."""

    def test_bench_selects_itu_gdmt(self):
        from struct import pack, unpack
        from tools.nokia.ghs import NativeHandshake, late_slot1
        from tools.nokia.training_messages import NativeMessages1

        image = late_slot1((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes())
        messages = NativeMessages1(NativeHandshake(image), shared_capabilities=True)
        n, manager = messages.native, messages.caps + 8
        word = lambda: unpack("<H", n.cpu.mem_read(messages.caps + 0x220, 2))[0]
        # select_itu_gdmt: G.dmt in the Annex A mode set (caps + 0x28d), then
        # the firmware's 0x13dbc/0xc2b0 and 0xc660. Mode word 0x402, operation
        # mode 4 (ITU G.dmt, Annex A plan), trellis kept by the +0x290 profile.
        self.assertEqual((word(), n._call(0xC454, manager), n._r32(messages.caps + 0x210)), (0x0402, 1, 4))
        self.assertTrue(n._call(0xBDA8, messages.caps + 0x10 + 21 * 16))
        # The same mode in the Annex B set (caps + 0x29e) adds bit 0x200:
        # 0x602 and operation mode 2, the Annex B carrier plan.
        n.cpu.mem_write(messages.caps + 0x28D, b"\x00")
        n.cpu.mem_write(messages.caps + 0x29E, b"\x02")
        n._call(0x13DBC, messages.caps)
        n._call(0xC660, manager, 1)
        self.assertEqual((word(), n._r32(messages.caps + 0x210)), (0x0602, 2))
        # The T1.413 branch, taken when the ITU bit is clear (the old bench
        # word 0x0200), writes 0x22 from 0xc5e8 into m28-m35: bits 29 and 33.
        n.cpu.mem_write(messages.caps + 0x220, pack("<H", 0x0200))
        self.assertEqual(n._call(0xC454, manager), 0)
        constant = n._call(0xC5E8, manager)
        self.assertEqual([28 + i for i in range(8) if constant >> i & 1], [29, 33])

    def test_capability_6_selects_the_c_msg_ra_layout(self):
        from tools.nokia.ghs import NativeHandshake, late_slot1
        from tools.nokia.training_messages import NativeMessages1

        image = late_slot1((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes())
        enabled = lambda n, caps, k: bool(n._call(0xBDA8, caps + 0x10 + 16 * k))
        # Bench mode 4: 0xbf5c disables 6 and 0xc254 clears it, so the
        # C-MESSAGES-RA extractor (0x2a78c) takes the capability-7 branch,
        # the Table 10-12 layout (max margin m32-m37, min m38-m43).
        itu = NativeMessages1(NativeHandshake(image), shared_capabilities=True)
        self.assertEqual((enabled(itu.native, itu.caps, 6), enabled(itu.native, itu.caps, 7)), (False, True))
        # The manager's reset alone (0xc1c8, as the bench ran before it set a
        # mode) enables every supported capability, 6 included. That branch
        # reads max margin from m35-m39: 31 dB arrives as 3.
        plain = NativeMessages1(NativeHandshake(image))
        n = plain.native
        n._call(0xC1C8, plain.caps + 8, n._r32(plain.message + 4))
        self.assertTrue(enabled(n, plain.caps, 6))

    def test_c_msg_ra_layout_per_mode(self):
        from tools.nokia.ghs import NativeHandshake, late_slot1
        from tools.nokia.training_messages import NativeMessages1

        image = late_slot1((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes())
        layouts = {}
        for mode in (1, 2, 4, 5, 6):     # mode 3's word depends on configuration
            messages = NativeMessages1(NativeHandshake(image))
            n, caps = messages.native, messages.caps
            n._call(0xC1C8, caps + 8, n._r32(messages.message + 4))
            n._call(0xBFA4, caps + 8, mode)
            six, seven = (n._call(0xBDA8, caps + 0x10 + 16 * k) for k in (6, 7))
            # 0x2a78c: capability 6 first, then 7 (G.992.1 Table 10-12).
            layouts[mode] = "other" if six else "G.992.1" if seven else "none"
        self.assertEqual(layouts, {1: "none", 2: "G.992.1", 4: "G.992.1", 5: "other", 6: "G.992.1"})

    def test_operation_mode_5_is_non_itu_lite(self):
        from struct import pack, unpack_from
        from tools.nokia.ghs import NativeHandshake, late_slot1
        from tools.nokia.training_messages import NativeMessages1

        image = late_slot1((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes())
        # Every call to the mode setter 0xbfa4 and the modes it can pass.
        modes = {at: r1_constants(image, at) for at in bl_sites(image, 0xBFA4)}
        self.assertEqual(modes, {
            0xC688: {2, 4},     # 0xc660, by the Annex B bit
            0xC6DC: {6},
            0x2CA84: {6}, 0x2CA9C: {6}, 0x2CAC0: {3}, 0x2CADC: {4},   # request handler 0x2c950
            0x2CC4A: {1, 3},    # event dispatcher 0x2cb80, by the Annex B bit
        })
        self.assertNotIn(pack("<I", 0xBFA5), image)

        def apply(mode):
            messages = NativeMessages1(NativeHandshake(image))
            n, caps = messages.native, messages.caps
            n._call(0xC1C8, caps + 8, n._r32(messages.message + 4))
            enabled = lambda: {k for k in range(32) if n._call(0xBDA8, caps + 0x10 + 16 * k)}
            before = enabled()
            n._call(0xBFA4, caps + 8, mode)
            off = before - enabled()        # disabled by the mode
            word = unpack_from("<H", n.cpu.mem_read(caps + 0x220, 2))[0]
            return word, n._call(0xC454, caps + 8), n._call(0xC51C, caps + 8), off

        self.assertEqual(apply(5), (0x104, 0, 1, {0, 7, 9, 10, 16, 20, 21}))
        self.assertEqual(apply(6), (0x508, 1, 1, {0, 3, 6, 10, 20}))

    def test_operation_mode_1_is_t1413_annex_b(self):
        from struct import unpack_from
        from tools.nokia.ghs import NativeHandshake, late_slot1
        from tools.nokia.training_messages import NativeMessages1

        image = late_slot1((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes())
        # Only 0x2cc4a passes 1, when the Annex B bit is set
        # (test_operation_mode_5_is_non_itu_lite pins the setter's callers).
        self.assertEqual(r1_constants(image, 0x2CC4A), {1, 3})
        # The stored mode has two readers: 0x16c3e tests 2, 3 and 4, and
        # 0x299b0 tests 5.
        self.assertEqual(bl_sites(image, 0xC3DC), [0x16C3E, 0x299B0])

        def apply(mode):
            messages = NativeMessages1(NativeHandshake(image))
            n, caps = messages.native, messages.caps
            n._call(0xC1C8, caps + 8, n._r32(messages.message + 4))
            enabled = lambda: {k for k in range(32) if n._call(0xBDA8, caps + 0x10 + 16 * k)}
            before = enabled()
            n._call(0xBFA4, caps + 8, mode)
            word = unpack_from("<H", n.cpu.mem_read(caps + 0x220, 2))[0]
            bits = tuple(n._call(a, caps + 8) for a in (0xC418, 0xC454, 0xC4B8, 0xC51C))
            return word, bits, before - enabled()

        # Annex B plan, not ITU, not G.dmt, not Lite; trellis (21) stays on.
        self.assertEqual(apply(1), (0x201, (1, 0, 0, 0), {4, 6, 7, 9, 10, 16, 26, 27, 31}))
        # Mode 3, T1.413 on the Annex A plan: the same word without 0x200.
        self.assertEqual(apply(3)[:2], (0x001, (0, 0, 0, 0)))

    def test_operation_mode_3_initialization(self):
        from struct import pack, unpack_from
        from tools.nokia.ghs import NativeHandshake, late_slot1
        from tools.nokia.training_messages import NativeMessages1

        image = late_slot1((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes())
        # 0x299a4 logs the two flags 0xc35c derives from the configuration.
        text = lambda pc, off: image[((pc + 4) & ~3) + off:].split(b"\0")[0]
        self.assertIn(b"ALCATEL PROPRIETARY", text(0x29C22, 0x1D4))        # flag A clear
        self.assertIn(b"VERSION 0 MODE STARTUP", text(0x29C36, 0x20C))     # flag B
        self.assertIn(b"STANDARD COMPLIANT", text(0x29C3A, 0x22C))         # flag A set

        def apply(value, version):
            messages = NativeMessages1(NativeHandshake(image))
            n, caps = messages.native, messages.caps
            n._call(0xC1C8, caps + 8, n._r32(messages.message + 4))
            config = n._r32(n._r32(caps + 8 + 4) + 0x88)
            n.cpu.mem_write(config + 0x16, pack("<HB", value, version))
            enabled = lambda: {k for k in range(32) if n._call(0xBDA8, caps + 0x10 + 16 * k)}
            before = enabled()
            n._call(0xBFA4, caps + 8, 3)
            word = unpack_from("<H", n.cpu.mem_read(caps + 0x220, 2))[0]
            flags = n._call(0xC3E8, caps + 8), n._call(0xC3F4, caps + 8)
            return word, flags, before - enabled()

        always = {7, 9, 10, 16, 21, 31}     # 0xbe4c, trellis by caps + 0x28e, and 31
        self.assertEqual(apply(0, 0), (0x001, (1, 0), always | {2, 4, 5, 6, 11, 26, 27}))
        self.assertEqual(apply(0x21, 0), (0x001, (1, 0), always | {2, 4, 5, 6, 11, 26, 27}))
        self.assertEqual(apply(0x22, 0), (0x001, (0, 1), always | {1, 22}))
        self.assertEqual(apply(0x22, 1), (0x001, (0, 0), always))

    def test_operation_mode_6_r_msg1(self):
        from unittest import mock
        from gdmt_init import Profile
        from tools.nokia import training, training_messages, training_reply
        from tools.nokia.ghs import late_slot1
        from tools.nokia.training_reply import bytes_to_bits

        image = late_slot1((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes())
        # 0x1f0e4 picks mode 6 (0xc6bc) when the agreed G.hs modes have
        # G.992.2 and not G.992.1; 0x1ed74 offers G.992.2 only with bit 0x8.
        self.assertEqual(r1_constants(image, 0x1F16E), {0, 1})

        class Captured(Exception):
            pass

        select, capture = training_messages.select_itu_gdmt, training_reply.capture_rate1

        def lite(native, caps):
            select(native, caps)
            native._call(0xBFA4, caps + 8, 6)
            self.assertEqual(native._r32(caps + 0x220) & 0xFFFF, 0x508)

        def stop(messages):
            raise Captured(capture(messages))

        with mock.patch.object(training_messages, "select_itu_gdmt", lite), \
             mock.patch.object(training_reply, "capture_rate1", stop):
            with self.assertRaises(Captured) as caught:
                training.run(image, native_rate1=True, native_messages=True, noise=0.0002,
                             profile=Profile(showtime_superframes=4))
        wire, header = caught.exception.args[0]
        bits = bytes_to_bits(wire)[400:448]
        # 0x2dfb2 sets trellis (m17) only outside Lite, as G.992.2 has none.
        # Framing m9-m10, m15 and max bits m0-m3 follow Table 32/G.992.2, but
        # the G.992.1 bits m12-m14 stay set where Table 32 reserves them.
        self.assertEqual([i for i, b in enumerate(bits) if b], [1, 2, 3, 9, 10, 12, 13, 14, 15])
        self.assertEqual((header["trellis"], header["framing"], header["max_bits"]), (0, 3, 14))

    def test_operation_mode_2_annex_b(self):
        from struct import pack, unpack_from
        from tools.nokia.ghs import Configuration, NativeHandshake, late_slot1
        from tools.nokia.training_messages import NativeMessages1

        image = late_slot1((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes())
        messages = NativeMessages1(NativeHandshake(image), shared_capabilities=True)
        n = messages.native
        channel = n._alloc(16)
        n._w32(channel + 4, n._r32(messages.message + 4))
        getter = lambda table, slot: unpack_from("<I", image, table + slot)[0] & ~1
        plans = {}
        for word in (0x402, 0x602):
            n.cpu.mem_write(messages.caps + 0x220, pack("<H", word))
            plans[word] = {name: n._call(getter(table, slot), channel) for name, table, slot in (
                ("up first", 0x890, 0x10), ("up last", 0x890, 0x14),
                ("R-MSG2", 0x890, 0x38), ("R-MSG2 second", 0x890, 0x3C),
                ("down first", 0x7E0, 0x10), ("pilot", 0x7E0, 0x34),
                ("C-MSG2", 0x7E0, 0x38), ("C-MSG2 second", 0x7E0, 0x3C))}
        # Annex B: pilot 96 (B.1.2), C-MSG2 on 75/91 (B.3.9), R-MSG2 on
        # 44/49 (B.3.10). The upstream range is 29-48, not B.1's 33-63.
        self.assertEqual(plans[0x602], {"up first": 29, "up last": 48, "R-MSG2": 44, "R-MSG2 second": 49,
                                        "down first": 63, "pilot": 96, "C-MSG2": 75, "C-MSG2 second": 91})
        self.assertEqual(plans[0x402], {"up first": 7, "up last": 29, "R-MSG2": 10, "R-MSG2 second": 20,
                                        "down first": 38, "pilot": 64, "C-MSG2": 43, "C-MSG2 second": 91})
        # The CLR offers G.992.1 Annex A only (SPar(1) 0x81), with or
        # without the Annex B bit, so G.hs can never agree Annex B or its
        # "tones 1 to 32" option.
        for word in (0x402, 0x602):
            clr = NativeHandshake(image, Configuration(dmt=word >> 1, lite=False)).compose("CLR")
            self.assertEqual(g.decode_modes(clr)[1].keys(), {"A"})
        # Mode 2 keeps trellis only with bit 0 of caps + 0x2a2.
        for profile, trellis in ((0, 0), (1, 1)):
            fresh = NativeMessages1(NativeHandshake(image))
            m, caps = fresh.native, fresh.caps
            m._call(0xC1C8, caps + 8, m._r32(fresh.message + 4))
            m.cpu.mem_write(caps + 0x2A2, pack("<H", profile))
            m._call(0xBFA4, caps + 8, 2)
            self.assertEqual((m._r32(caps + 0x220) & 0xFFFF, m._call(0xBDA8, caps + 0x10 + 21 * 16)), (0x602, trellis))

    def test_teq_solver_is_skipped_in_lite(self):
        from struct import unpack_from
        from tools.nokia.ghs import late_slot1

        image = late_slot1((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes())
        text = lambda address: image[address:].split(b"\0")[0]
        literal = lambda pc, offset: unpack_from("<I", image, ((pc + 4) & ~3) + offset)[0]
        # 0x2ef98 "Calculate final TEQ" is the solver's only caller.
        self.assertEqual(bl_sites(image, 0x30974), [0x2F010])
        self.assertEqual(text(((0x2EF9E + 4) & ~3) + 0x120), b"Calculate final TEQ \r\n")
        # isLITE (0xc51c) at 0x2efea; non-zero branches past the solver.
        self.assertEqual(bl_sites(image, 0xC51C, 0x2F000)[-1], 0x2EFEA)
        self.assertEqual(unpack_from("<HH", image, 0x2EFF8), (0x2800, 0xD115))   # cmp r0, #0; bne 0x2f028
        # Lite taps by estimated downstream attenuation (0.5 dB units).
        tables = [literal(0x2F042, 0xE0), literal(0x2F04C, 0xD8), literal(0x2F050, 0xD8)]
        self.assertEqual(tables, [0x40754, 0x40814, 0x40854])
        self.assertEqual(unpack_from("<HH", image, 0x2F03C), (0x2932, 0xDA02))   # cmp r1, #50; bge
        self.assertEqual(unpack_from("<H", image, 0x2F046)[0], 0x295E)           # cmp r1, #94
        self.assertEqual([unpack_from("<h", image, t)[0] for t in tables], [4095, 3752, -2750])

    def test_peer_vendor_classes(self):
        from struct import pack
        from tools.nokia.ghs import NativeHandshake, late_slot1

        image = late_slot1((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes())
        n = NativeHandshake(image)
        record = 0x40694      # +0 provider code, +4 revision, +8/+0xc T1.413 ID/revision, +0x14 source

        def classify(source, code=b"\0" * 4, revision=0, t1413=0, t1413_revision=0):
            n.cpu.mem_write(record, code[::-1] + pack("<H", revision))
            n.cpu.mem_write(record + 8, pack("<II", t1413, t1413_revision))
            n.cpu.mem_write(record + 0x14, pack("<I", source))
            return n._call(0x2871C)

        # Source 2: the G.994.1 provider code.
        self.assertEqual(classify(2, b"ALCB", 5), 4)
        self.assertEqual(classify(2, b"ANDV", 1), 3)
        self.assertEqual(classify(2, b"ANDV", 0), 1)
        self.assertEqual((classify(2, b"GSPN", 1), classify(2, b"GSPN", 2)), (2, 0))
        self.assertEqual(classify(2, b"TSTC", 0), 0)
        self.assertEqual(classify(2), 0)            # the bench's zero vendor ID
        # Source 1: the T1.413 vendor ID and revision, paired the same way.
        self.assertEqual(classify(1, t1413=0x22), 4)
        self.assertEqual((classify(1, t1413=0x1C, t1413_revision=3), classify(1, t1413=0x1C, t1413_revision=9)), (3, 1))
        self.assertEqual((classify(1, t1413=0x46, t1413_revision=0x12), classify(1, t1413=0x39, t1413_revision=1)), (2, 2))
        # The workarounds keyed on it, by their own log strings.
        text = lambda pc, offset: image[((pc + 4) & ~3) + offset:].split(b"\0")[0]
        self.assertEqual(text(0x7384, 0x34), b"use elliptic biquad filter for ADI\r\n")
        self.assertIn(b"GSPN: wait 100 msec", text(0x30D6C, 0x130))
        self.assertIn(b"complex conjugate on tones 32-64", text(0x3105A, 0x5C))
        self.assertIn(b"CODING GAIN SETTINGS FOR GSI", text(0x2E222, 0x110))
        self.assertEqual(text(0x8ADE, 0x74), b"setTargetMargin: margin = %d")
        self.assertEqual(len(bl_sites(image, 0x2871C)), 13)

    def test_peer_vendor_record_setter(self):
        from struct import unpack_from
        from tools.nokia.ghs import NativeHandshake, late_slot1

        image = late_slot1((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes())
        record = 0x40694
        # The image's initial record: ALCB, T1.413 vendor 0x22, source 0.
        self.assertEqual(image[record:record + 4][::-1], b"ALCB")
        self.assertEqual(unpack_from("<II", image, record + 8)[0], 0x22)
        self.assertEqual(unpack_from("<I", image, record + 0x14)[0], 0)
        # 0x28694(field, ...) is variadic: push {r0-r3} before the frame.
        self.assertEqual(unpack_from("<H", image, 0x28694)[0], 0xB40F)
        self.assertEqual(len(bl_sites(image, 0x28694)), 7)
        # Field 2 (source) and field 0 (G.hs vendor) come from vtable methods.
        self.assertEqual(unpack_from("<I", image, 0xB5C)[0], 0x7B65)
        self.assertEqual(unpack_from("<I", image, 0x968)[0], 0x30CB1)
        text = lambda pc, offset: image[((pc + 4) & ~3) + offset:].split(b"\0")[0]
        self.assertEqual((text(0x7B76, 0x68), text(0x7B7C, 0x70)), (b"ITU_HS_FOUND", b"ANSI_FOUND"))
        self.assertEqual(text(0x30CEA, 0x11C), b"vendor code: %x\r\n")

        n = NativeHandshake(image)
        # Until the source is set the class is 0, even with the ALCB default.
        self.assertEqual(n._call(0x2871C), 0)
        n._call(0x28694, 2, 2)                                   # ITU_HS_FOUND
        self.assertEqual(n._call(0x2871C), 4)
        n._call(0x28694, 0, unpack_from("<I", b"VDNA")[0], 0, 0)  # provider ANDV, version 0
        self.assertEqual(n._call(0x2871C), 1)
        n._call(0x28694, 2, 1)                                   # ANSI_FOUND: T1.413 ID 0x22
        self.assertEqual(n._call(0x2871C), 4)
        n._call(0x28694, 1, 0x39, 1, 0)
        self.assertEqual(n._call(0x2871C), 2)
        self.assertEqual(n._call(0x28694, 6, 0), 0xFFFFFFFF)     # unknown field: -1

    def test_interop_restart_heuristic(self):
        from struct import pack, unpack_from
        from tools.nokia.ghs import NativeHandshake, late_slot1

        image = late_slot1((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes())
        text = lambda pc, offset: image[((pc + 4) & ~3) + offset:].split(b"\0")[0]
        # The C-MSG2 handler restarts initialization (event 0xf) when 0x287c0 says so.
        self.assertEqual(bl_sites(image, 0x287C0), [0x2A4A6])
        self.assertEqual(text(0x2A4AE, 0x98), b"Initialization is stopped because of interop issues\r\n")
        self.assertEqual(bl_sites(image, 0x114E4)[2], 0x2A4B8)
        self.assertEqual(unpack_from("<H", image, 0x114EE)[0], 0x210F)          # movs r1, #0xf
        # The flag's only effect: the nominal TX gain is divided by 2.5.
        self.assertEqual(sorted(bl_sites(image, 0x28884)), [0x19670, 0x287C4, 0x28804, 0x30D0A])
        self.assertEqual(text(0x19678, 0x3C), b"sending less power in upstream for ADI interop\r\n")
        self.assertEqual(unpack_from("<f", image, 0x196EC)[0], 2.5)

        def run(vendor=(0x1C, 9), source=1, f3=200_000_000, f4=20, f5=300, flag=0):
            n = NativeHandshake(image)
            n._call(0x28694, 2, source)
            n._call(0x28694, 1, vendor[0], vendor[1], 0)
            for field, value in ((3, f3), (4, f4), (5, f5)):
                n._call(0x28694, field, value)
            n.cpu.mem_write(0x40694 + 0x28, pack("<I", flag))
            restart = n._call(0x287C0)
            return restart, unpack_from("<I", bytes(n.cpu.mem_read(0x40694 + 0x28, 4)))[0], n

        self.assertEqual(NativeHandshake(image)._call(0x287C0), 0)             # image defaults
        self.assertEqual(run()[:2], (1, 1))                                    # arm
        for change in ({"f3": 100_000_000}, {"f4": 15}, {"f4": 40}, {"f5": 400},
                       {"vendor": (0x1C, 8)}, {"vendor": (0x22, 0)}):
            self.assertEqual(run(**change)[:2], (0, 0), change)
        self.assertEqual(run(f4=16)[0], 1)
        self.assertEqual(run(f4=39, f5=399)[0], 1)
        self.assertEqual(run(flag=1)[:2], (0, 1))                              # stays armed
        self.assertEqual(run(flag=1, f3=50_000_000)[:2], (1, 0))               # disarm
        self.assertEqual(run(flag=1, vendor=(0x22, 0))[:2], (1, 0))
        # A T1.413 Globespan peer restarts once; a G.994.1 one doesn't.
        restart, _, n = run(vendor=(0x39, 1))
        self.assertEqual((restart, n._call(0x287C0)), (1, 0))
        self.assertEqual(run(vendor=(0x39, 1), source=2)[0], 0)

    def test_interop_restart_inputs(self):
        from struct import pack, unpack, unpack_from
        import unicorn.arm_const as A
        from tools.nokia.ghs import NativeHandshake, late_slot1

        image = late_slot1((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes())
        text = lambda pc, offset: image[((pc + 4) & ~3) + offset:].split(b"\0")[0]
        double = lambda at: unpack("<d", image[at + 4:at + 8] + image[at:at + 4])[0]   # FPA word order
        # Field 3: 0x31398 (subscribed by 0x30cb0) divides P_tot by 10^(gain/10).
        self.assertEqual(unpack_from("<I", image, 0x30E9C)[0], 0x31399)
        self.assertEqual(bl_sites(image, 0x19BC4), [0x2FC5C, 0x313A6])
        self.assertEqual(bl_sites(image, 0x7D54), [0x164AE, 0x313BA])
        self.assertEqual(double(0x31440), 10.0)
        self.assertEqual(unpack_from("<HH", image, 0x31410), (0x1C01, 0x2003))   # adds r1, r0; movs r0, #3
        self.assertEqual([text(pc, off) for pc, off in ((0x19D1C, 0x4C), (0x19D2E, 0x50))],
                         [b"P_Rx      =  %e \r\n", b"P_echo    =  %e \r\n"])
        self.assertEqual(text(0x80D2, 0x18), b"Putting analog gain to %i dB\r\n")
        # Field 4: 0x161d4 rounds 2x the attenuation in dB into the channel's
        # halfword +0x56 (R-MSG-RA/R-MSG2) and passes half of it on.
        self.assertEqual(bl_sites(image, 0x161D4), [0x2B59A])
        self.assertEqual([double(a) for a in (0x16330, 0x16338, 0x16340, 0x1634C)],
                         [2.0 ** 30, -10.0, 14.91, 2.0])
        self.assertAlmostEqual(unpack_from("<f", image, 0x16348)[0], 24.07, places=5)
        self.assertEqual(unpack_from("<4H", image, 0x1631A),
                         (0x82C8, 0x8AC8, 0x0841, 0x2004))   # strh +0x16; ldrh; lsrs r1, #1; movs r0, #4

        # The float library helpers, confirmed by running them.
        n = NativeHandshake(image)

        def d(x):
            lo, hi = unpack("<II", pack("<d", x))
            return hi, lo

        def call(addr, a, b):
            n._call(addr, *d(a), *d(b))
            hi, lo = (n.cpu.reg_read(A.UC_ARM_REG_R0), n.cpu.reg_read(A.UC_ARM_REG_R1))
            return unpack("<d", pack("<II", lo, hi))[0]

        self.assertEqual(call(0x36CFC, 3.0, 10.0), 0.3)                   # a / b
        self.assertEqual(call(0x35A70, 10.0, 2.0), 100.0)                 # a ** b
        self.assertAlmostEqual(call(0x36268, 4.0, 10.0), 2.5)             # b / a
        self.assertAlmostEqual(call(0x36458, 1000.0, 0.0), 3.0)           # log10 a

    def test_globespan_restart(self):
        from struct import unpack_from
        from tools.nokia.ghs import NativeHandshake, late_slot1

        image = late_slot1((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes())
        # The restart posts reason 0xf as message 0x204; nothing in the image reads it back.
        self.assertEqual(unpack_from("<2H", image, 0x2CE4A), (0x2181, 0x0089))  # movs r1, #0x81; lsls r1, #2
        self.assertEqual(unpack_from("<I", image, 0x13E3C)[0], 0x3FB30)
        # Training +0x24 gates the 100 ms GSPN wait: 0 on the T1.413 path.
        self.assertEqual(bl_sites(image, 0x11428), [0x2CAA8, 0x2CC56, 0x2CC68])
        self.assertEqual([r1_constants(image, at) for at in (0x2CAA8, 0x2CC56, 0x2CC68)], [{1}, {0}, {1}])
        self.assertEqual(unpack_from("<4H", image, 0x30D5E), (0x6A78, 0x2801, 0xD121, 0xF7F7))
        self.assertEqual(unpack_from("<H", image, 0x30D72)[0], 0x2064)          # movs r0, #100
        # The conjugate fix: slot +0x28 of the training vtable; ends the tone range at 32.
        self.assertEqual(unpack_from("<I", image, 0x980)[0], 0x31039)
        self.assertEqual(unpack_from("<H", image, 0x31074)[0], 0x2220)          # movs r2, #0x20

        n = NativeHandshake(image)
        n._call(0x28694, 2, 1)                       # attempt 1: ANSI_FOUND
        self.assertEqual(n._call(0x2871C), 4)        # before C-MSG1: the image's 0x22
        n._call(0x28694, 1, 0x39, 1, 0)              # C-MSG1: Globespan
        self.assertEqual((n._call(0x2871C), n._call(0x287C0)), (2, 1))
        n._call(0x28694, 2, 1)                       # attempt 2: ANSI_FOUND again
        self.assertEqual(n._call(0x2871C), 2)        # Globespan already, before C-MSG1
        self.assertEqual(n._call(0x287C0), 0)        # and no second restart

    def test_capability_10_is_written_but_never_read(self):
        from tools.nokia.ghs import NativeHandshake, late_slot1
        from tools.nokia.training_messages import NativeMessages1

        image = late_slot1((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes())
        entry = lambda n, caps: (n._r32(caps + 0xB0), n._r32(caps + 0xB4))   # supported, enabled
        # Every operation mode disables it (0xbe4c, 0xbef0, 0xbf5c); 0xc274
        # also marks it unsupported, with 7, 9 and 16, when no DMT mode is
        # selected. Mode 4 leaves it supported but disabled.
        itu = NativeMessages1(NativeHandshake(image), shared_capabilities=True)
        self.assertEqual(entry(itu.native, itu.caps), (1, 0))
        # Only the manager's reset enables it. No code in the image reads the
        # entry, and a full dispatch run to SHOWTIME never touches it.
        plain = NativeMessages1(NativeHandshake(image))
        n = plain.native
        n._call(0xC1C8, plain.caps + 8, n._r32(plain.message + 4))
        self.assertEqual(entry(n, plain.caps), (1, 1))

    def test_idle_gain_sets_the_pilot(self):
        from struct import pack
        from tools.nokia.ghs import NativeHandshake, late_slot1

        n = NativeHandshake(late_slot1((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes()))
        channel = n._alloc(0x100)
        # Fields the idle-tone routine 0x9abc saw on the dispatch link:
        # base 0, step 16 (1 dB), grid offset 8; gains in 1/16 dB.
        n.cpu.mem_write(channel + 0x64, pack("<hhhh", 0, 0, 16, 8))

        def idle(x, base=0):
            gain = n._call(0x90CC, channel, x & 0xFFFF, base)
            return gain - (1 << 32) if gain >> 31 else gain

        self.assertEqual(idle(-16), -8)          # pilot target base - step, rounded up
        self.assertEqual(sorted({idle(x) for x in range(-64, 65)}), [-40, -24, -8, 8, 24, 40])
        self.assertEqual(round(512 * 10 ** (-8 / 16 / 20)), 483)

    def test_probe_pilot_lacks_the_idle_gain(self):
        from struct import Struct, pack
        from tools.nokia_m1122 import Channel, modem_images

        images = modem_images((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes())
        guest = Channel(images["late_1"], "late_1")
        cpu, base, rows, total = guest.cpu, 0x110000, 0x111000, 0x112000
        cpu.mem_map(base, 0x10000)
        record = Struct("<BBhhh")      # active, bits, gain, residual, margin
        cpu.mem_write(rows, record.pack(1, 8, 24, 0, 0) + record.pack(1, 0, 0, 0, 0)
                      + record.pack(0, 0, 0, 0, 0))
        # A loaded tone, an active pilot with no bits, an inactive tone, with
        # the channel fields of the dispatch run: base 0, step 16, offset 8.
        state = bytearray(0x80)
        state[0x3C:0x40] = pack("<I", rows)
        state[0x64:0x6C] = pack("<hhhh", 0, 0, 16, 8)
        state[0x78:0x7C] = pack("<HH", 13, 2)
        cpu.mem_write(base, bytes(state))
        cpu.mem_write(total, pack("<f", 0.0))
        # 0x9abc is called only by the final allocator 0x9f14, which the
        # standalone bit_load (0x9b8c) never runs.
        guest.call(0x9ABC, total, 0, obj=base, limit=100_000)
        self.assertEqual([r[:3] for r in record.iter_unpack(cpu.mem_read(rows, 24))],
                         [(1, 8, 24), (1, 0, -8), (0, 0, 0)])
        self.assertEqual(guest.message_gain(-8), 483)

    def test_carrier_plan_getters(self):
        from struct import pack
        from tools.nokia.ghs import NativeHandshake, late_slot1
        from tools.nokia.training_messages import NativeMessages1

        image = late_slot1((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes())
        messages = NativeMessages1(NativeHandshake(image), shared_capabilities=True)
        n = messages.native
        channel = n._alloc(16)
        n._w32(channel + 4, n._r32(messages.message + 4))
        plans = {}
        for word in (0x402, 0x602):
            n.cpu.mem_write(messages.caps + 0x220, pack("<H", word))
            # TX vtable 0x890 +0x10/+0x14; RX vtable 0x7e0 +0x10/+0x14/+0x34.
            plans[word] = tuple(n._call(f, channel) for f in (0x1A59C, 0x1A5B8, 0xDBE4, 0xDD44, 0xDC24))
        # Bit 0x200 (0xc418) picks the Annex B plan. Annex A upstream ends at
        # 29, though G.992.1 Annex A allows carriers up to 31.
        self.assertEqual(plans, {0x402: (7, 29, 38, 255, 64), 0x602: (29, 48, 63, 255, 96)})

    def test_r_msg_ra_k_omits_overhead_bytes(self):
        from struct import pack
        from tools.nokia.ghs import NativeHandshake, late_slot1
        from tools.nokia.training_messages import NativeMessages1

        image = late_slot1((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes())
        messages = NativeMessages1(NativeHandshake(image), shared_capabilities=True)
        n = messages.native
        self.assertEqual(n._r32(messages.caps + 0x21C), 3)     # framing structure 3
        # 0x15470(interleaved, _, framing): overhead bytes per buffer, the
        # bytes 7.4.1.2 counts inside KF and KI.
        self.assertEqual([(n._call(0x15470, 0, 0, f), n._call(0x15470, 1, 0, f)) for f in range(4)],
                         [(1, 3), (1, 3), (1, 1), (0, 1)])
        channel = n._alloc(0x100)
        n._w32(channel + 4, n._r32(messages.message + 4))
        for bmax, k in ((3010, 361), (3009, 361)):
            n.cpu.mem_write(channel + 0x66, pack("<Hh", 217, bmax))
            # K = floor((Bmax - 113) / 8) - 1. 10.9.2.8 needs K = 362 at Bmax 3009.
            self.assertEqual(n._call(0x2E48C, channel), k)


@unittest.skipUnless(ROM_DIR and find_spec("unicorn"), "requires archived fixtures and Unicorn")
class NokiaConformanceTests(unittest.TestCase):
    """One native-dispatch run of the 2230 slot 1 firmware, every verdict pinned."""

    @classmethod
    def setUpClass(cls):
        from tools.nokia.ghs import late_slot1

        image = late_slot1((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes())
        cls.findings, cls.result = c.audit(image, noise=0.0002)

    def test_link_and_coverage(self):
        self.assertTrue(self.result.link_up)
        rules = [f.rule for f in self.findings]
        self.assertEqual(len(rules), len(set(rules)))
        self.assertEqual(len(rules), 46)

    def test_every_verdict(self):
        departures = {f.rule: f.verdict for f in self.findings if f.verdict != c.CONFORMS}
        self.assertEqual(departures, {
            "Bmax = 8(K + R/S) [+ roundup(ncloaded/2) + 4 with trellis]": c.DEVIATES,
            "Pilot g64 = gsync (RMS of loaded gi)": c.DEVIATES,
            c.WIDE_RULE: c.DEVIATES,
        })
        self.assertTrue(all(f.level == "shall" for f in self.findings if f.verdict == c.DEVIATES))

    def test_deviation_details(self):
        detail = {f.rule: f.detail for f in self.findings}
        self.assertTrue(detail["Bmax = 8(K + R/S) [+ roundup(ncloaded/2) + 4 with trellis]"]
                        .startswith("Bmax 3010; K 361, R 0, ncloaded 217, trellis True give 3001"))
        self.assertTrue(detail["Pilot g64 = gsync (RMS of loaded gi)"].startswith("g64 483, gsync 528.18"))
        self.assertEqual(detail[c.WIDE_RULE], "C-B&G loads 30 (14 bits), 31 (14 bits); the firmware "
                         "accepted it but maps only 7-29: 317 of 345 bits per symbol")
        self.assertIn("provider b'ALCB'", detail["CLR NS block country code"])


if __name__ == "__main__":
    unittest.main()
