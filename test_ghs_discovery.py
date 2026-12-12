"""G.hs offering several G.992.1 annexes at once (G.994.1 §§6.1, 9.2)."""
import unittest

from ghs_negotiation import (AnnexA, DEFAULT_CAPABILITIES, Message, Negotiation, decode,
                             decode_modes, encode_modes, select_mode)
from ghs_pcm import NegotiationTimeout, Receiver, Transmitter, simulate_negotiation

CAPS = DEFAULT_CAPABILITIES                   # R-ACK1 | R-ACK2 | ATM = 0x13.
CLR_HEAD = "03010000000000000000808084"      # Type, revision, vendor ID, NPar(1).


class MessageTests(unittest.TestCase):
    def test_three_modes_in_spar1_bit_order(self):
        # SPar(1) 0x87: Annexes A, B, C. Then one Par(2) per mode, bits 7-8
        # set (NPar(2) only); Annex C CLR also sets DBM (bit 3).
        wire = encode_modes(Message.CLR, {"C": CAPS, "A": CAPS, "B": CAPS})
        self.assertEqual(wire.hex(), CLR_HEAD + "87" + "d3" + "d3" + "d7")
        message, modes = decode_modes(wire)
        self.assertEqual(message, Message.CLR)
        self.assertEqual(list(modes), ["A", "B", "C"])
        self.assertEqual(modes["C"], CAPS | AnnexA(4))

    def test_unknown_modes_are_parsed_and_ignored(self):
        # G.992.2 Annex A/B (SPar(1) bit 4) with a two-octet Par(2) block.
        wire = bytes.fromhex(CLR_HEAD + "89" + "d3" + "01c0")
        self.assertEqual(decode_modes(wire), (Message.CLR, {"A": CAPS}))
        self.assertEqual(decode(wire), (Message.CLR, CAPS))

    def test_malformed_blocks(self):
        for tail in ("83d3",          # Two modes, one Par(2) block.
                     "81d3d3",        # A trailing octet.
                     "01d3"):         # SPar(1) without its delimiting bit.
            with self.subTest(tail=tail), self.assertRaises(ValueError):
                decode_modes(bytes.fromhex(CLR_HEAD + tail))
        with self.assertRaises(ValueError):
            decode_modes(bytes.fromhex("0001808080" + "83d2d2"))    # MS selecting two.
        with self.assertRaises(ValueError):
            encode_modes(Message.MS, {"A": CAPS, "B": CAPS})
        with self.assertRaises(ValueError):
            decode(bytes.fromhex(CLR_HEAD + "82d3"))                # B where A is expected.

    def test_selection_follows_preference_and_heard_sets(self):
        local = {"C": CAPS, "B": CAPS, "A": CAPS}
        self.assertEqual(select_mode(local, {"A": CAPS, "B": CAPS})[0], "B")
        self.assertEqual(select_mode(local, {"A": CAPS, "B": CAPS}, heard="A")[0], "A")
        self.assertEqual(select_mode(local, {"A": AnnexA.STM | AnnexA.R_ACK2, "B": CAPS})[0], "B")
        self.assertEqual(select_mode(local, {"A": CAPS}, heard="B"), (None, AnnexA(0)))

    def test_ms_for_a_mode_not_offered_is_ignored(self):
        central = Negotiation("c", {"A": CAPS, "B": CAPS})
        central.start(0)
        central.receive(1, encode_modes(Message.CLR, {"A": CAPS}))
        central.receive(2, bytes.fromhex("1001"))
        ms_b = encode_modes(Message.MS, {"B": AnnexA.R_ACK2 | AnnexA.ATM})
        self.assertEqual(central.receive(3, ms_b), ())
        ms_a = encode_modes(Message.MS, {"A": AnnexA.R_ACK2 | AnnexA.ATM})
        self.assertEqual(len(central.receive(4, ms_a)), 1)
        self.assertEqual(central.annex, "A")


class CarrierTests(unittest.TestCase):
    def test_receiver_reports_the_sets_present(self):
        from ghs_startup import Signal
        for sent, listened, heard in (("AB", "ABC", "AB"), ("C", "AC", "C"), ("ABC", "B", "B")):
            tx, rx = Transmitter("c", sent), Receiver("c", annex=listened)
            for _ in range(40):
                rx.receive(list(tx.emit(Signal.C_TONES)))
            with self.subTest(sent=sent, listened=listened):
                self.assertEqual(set(rx.heard), set(heard))


class PcmDiscoveryTests(unittest.TestCase):
    def test_common_annex_is_found_over_pcm(self):
        r, c = simulate_negotiation(8534, gain=-0.27, noise=0.05, reverse_delay=3151,
                                    remote_capabilities={"C": CAPS, "B": CAPS, "A": CAPS},
                                    central_capabilities={"A": CAPS, "B": CAPS})
        self.assertEqual((r.negotiation.annex, c.negotiation.annex), ("B", "B"))
        self.assertEqual(r.mode, "G.dmt Annex B")
        self.assertEqual(set(r.rx.detected), {"A", "B"})
        self.assertEqual(set(c.rx.detected), {"A", "B"})

    def test_annex_c_only_central(self):
        r, c = simulate_negotiation(remote_capabilities={"A": CAPS, "C": CAPS},
                                    central_capabilities={"C": CAPS})
        self.assertEqual(c.mode, "G.dmt Annex C")
        self.assertTrue(r.negotiation.selection & AnnexA(4) == AnnexA(0))   # Dual bitmap.

    def test_no_common_carrier_set_never_starts(self):
        with self.assertRaises(NegotiationTimeout):
            simulate_negotiation(remote_capabilities={"B": CAPS}, central_capabilities={"A": CAPS})


if __name__ == "__main__":
    unittest.main()
