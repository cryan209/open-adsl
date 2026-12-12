"""G.992.1 Annex B wire, spectrum and sampled link checks."""
import math
import unittest

import annex_b as b
import bitloading as bl
import dmt
import gdmt_init as init
import gdmt_training as training
import ghs
import ghs_negotiation as neg
import psd
from firmware_fft import needs_exact_transform


class HandshakeTests(unittest.TestCase):
    def test_carrier_sets_and_mode_octets(self):
        selection = neg.AnnexA.R_ACK2 | neg.AnnexA.ATM
        for annex, mode, up, down in (("B", 0x82, (37, 45, 53), (72, 88, 96)),
                                      ("C", 0x84, (7, 9), (12, 14, 64))):
            segment = bytes.fromhex("0001808080") + bytes([mode, 0xd2])
            self.assertEqual(neg.encode(neg.Message.MS, selection, annex=annex), segment)
            self.assertEqual(neg.decode(segment, annex=annex), (neg.Message.MS, selection))
            with self.assertRaises(ValueError):
                neg.decode(segment)
            for side, expected in (("r", up), ("c", down)):
                samples = ghs.table(side, annex)
                bins = dmt.spectrum(samples * 2)
                self.assertEqual([k//2 for k in range(256) if abs(bins[k]) > .1], list(expected))

    def test_annex_option(self):
        caps = neg.DEFAULT_CAPABILITIES
        extra = caps | neg.ANNEX_OPTION
        self.assertTrue(neg.select(extra, extra, annex="B") & 4)
        self.assertFalse(neg.select(extra, caps, annex="B") & 4)
        self.assertEqual(neg.encode(neg.Message.CLR, caps, annex="C")[-2:], b"\x84\xd7")
        r = neg.Negotiation("r", caps, "C")
        r.start(0)
        r.receive(1, neg.encode(neg.Message.CL, extra, annex="C"))
        self.assertEqual(int(r.selection), 0x16)


class AnnexBTests(unittest.TestCase):
    @needs_exact_transform("samples exact to 10 places")
    def test_upstream_transform_and_prefix(self):
        bins = training.r_reverb_bins("B")
        self.assertEqual(set(bins), set(range(33, 64)))
        native = dmt.with_prefix(training.r_reverb("B"))[::4]
        self.assertEqual(len(native), 136)
        self.assertEqual(native[:8], native[-8:])
        for k in (0, 1, 32, 33, 44, 49, 63, 64):
            z = sum(x * complex(math.cos(a), -math.sin(a))
                    for n, x in enumerate(native[8:]) for a in [math.tau*k*n/128])
            self.assertAlmostEqual(abs(z - bins.get(k, 0)), 0, places=10)
        self.assertEqual(init.medley_bins("up", 0, annex="B"), bins)
        later = init.medley_bins("up", 1, annex="B")
        self.assertEqual(later[33], bins[34])  # 128 mod 63 = two PRU bits.
        self.assertEqual(init.medley_bins("up", 63, annex="B"), bins)

    @needs_exact_transform("unused bins below 1e-6")
    def test_wire_and_tone_limits(self):
        entries = (bl.Entry(),) * 62 + (bl.Entry(7, 512),)
        wire = bytes(124) + bytes.fromhex("0720")
        self.assertEqual(bl.encode("c", entries, annex="B"), wire)
        self.assertEqual(bl.decode("c", wire, annex="B"), entries)
        with self.assertRaises(ValueError):
            bl.decode("c", wire)
        for samples, expected in ((init.c_byte(0, 0, "B"), {75,76,77,78,91,92,93,94,96}),
                                  (init.r_byte(0, "B"), {44,45,46,47,49,50,51,52})):
            bins = dmt.spectrum(samples[dmt.CP:])
            self.assertEqual({k for k in range(256) if abs(bins[k]) > 1e-6}, expected)

    def test_masks_and_power(self):
        self.assertEqual(b.mask("R", 50000), -90)
        self.assertAlmostEqual(b.mask("C", 60000), -90 + 12*math.log2(1.2))
        self.assertEqual(b.mask("C", 60000, "4B3T"), -90)
        self.assertIsNone(b.mask("R", 100000))
        self.assertEqual(b.mask("R", 276000), -34.5)
        self.assertAlmostEqual(b.mask("R", 552000), -82.5)
        self.assertAlmostEqual(b.mask("C", 2208000), -72.5)
        self.assertEqual(b.window_limit("R", 1221000), -30)
        self.assertEqual(b.window_limit("C", 4545000), -50)
        self.assertAlmostEqual(psd.Rules("C", 2, annex="B").max_aggregate, 15.9)
        self.assertEqual(psd.Rules("R", annex="B").max_aggregate, 13.3)
        self.assertEqual([b.power_cutback(x) for x in (-1, 0, 1.5, 3, 4.5, 6, 7.5, 9)],
                         [0, 1, 2, 3, 4, 5, 6, 6])

    def test_b43_to_binary_payload(self):
        packets = (bytes(range(256)), b"annex B")
        result = init.run(8534, gain=-.5, reverse_gain=.42, reverse_delay=3151, noise=.002,
                          profile=init.Profile(annex="B", aal5_down=packets, aal5_up=packets))
        self.assertTrue(result.link_up, (result.central_reason, result.remote_reason))
        self.assertEqual(result.up_table[0], result.up_table[1])
        self.assertEqual(len(result.up_table[0]), 63)
        self.assertFalse(any(e.gain for e in result.up_table[0][:32]))
        self.assertEqual(result.down_table[0], result.down_table[1])
        self.assertEqual(result.down_table[0][95], bl.Entry(0, 512))
        self.assertFalse(any(e.bits for e in result.down_table[0][:64]))
        times = {event: sample for sample, event in result.trace}
        self.assertEqual(times["C-CRC5"] - times["C-B&G"], 126*dmt.SYMBOL)
        for counts in (result.upstream, result.downstream):
            self.assertEqual(counts["aal5_packets"], packets)
            self.assertEqual(counts["crc_errors"], 0)
        for report in result.transmit.values():
            self.assertFalse(report["violations"], report["violations"])


if __name__ == "__main__":
    unittest.main()
