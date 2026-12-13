import unittest

from ghs_negotiation import AnnexA, DEFAULT_CAPABILITIES, Message, Negotiation, decode, encode
from ghs_pcm import simulate_negotiation


class NegotiationTests(unittest.TestCase):
    def test_nonstandard_blocks_do_not_invent_modes(self):
        header = bytes.fromhex("0301b500000000000000c0808480")
        blocks = bytes.fromhex("0207b50000000000010ab500000000001413c13a")
        self.assertEqual(decode(header + blocks), (Message.CLR, AnnexA(0)))
        for suffix in (b"", b"\x00", b"\x01\x05abcde", blocks[:-1],
                       blocks + b"!", b"\x03" + blocks[1:]):
            with self.assertRaises(ValueError):
                decode(header + suffix)
        standard = encode(Message.CL, DEFAULT_CAPABILITIES)
        mixed = standard[:10] + b"\xc0" + standard[11:] + blocks
        self.assertEqual(decode(mixed), (Message.CL, DEFAULT_CAPABILITIES))
        with self.assertRaises(ValueError):
            decode(standard + blocks)

    def test_revision_three_short_ack_only(self):
        self.assertEqual(decode(bytes.fromhex("1003")), (Message.ACK, AnnexA(0)))
        for bad in ("100300", "0303", "1000"):
            with self.assertRaises(ValueError):
                decode(bytes.fromhex(bad))

    def test_wire_fields(self):
        vectors = (
            (Message.CLR, DEFAULT_CAPABILITIES, "0301000000000000000080808481d3"),
            (Message.CL, DEFAULT_CAPABILITIES, "0201000000000000000080808481d3"),
            (Message.MS, AnnexA.R_ACK2 | AnnexA.ATM, "000180808081d2"),
            (Message.MS, AnnexA(0), "000180808080"),
            (Message.ACK, AnnexA(0), "1001"),
        )
        for message, options, wire in vectors:
            with self.subTest(message=message, options=options):
                self.assertEqual(encode(message, options), bytes.fromhex(wire))
                self.assertEqual(decode(bytes.fromhex(wire)), (message, options))

        # An MS cannot select both training sequences or two transports.
        for wire in ("000180808081d3", "000180808081da", "00018080808152"):
            with self.assertRaises(ValueError):
                decode(bytes.fromhex(wire))

    def test_out_of_order_and_unadvertised_modes_are_not_acknowledged(self):
        central = Negotiation("c", DEFAULT_CAPABILITIES)
        central.start(0)
        ms_atm = bytes.fromhex("000180808081d2")
        ms_stm = bytes.fromhex("000180808081ca")
        ack = bytes.fromhex("1001")
        self.assertEqual(central.receive(1, ms_atm), ())
        central.receive(2, encode(Message.CLR, DEFAULT_CAPABILITIES))
        self.assertEqual(central.receive(3, ms_atm), ())
        central.receive(4, ack)
        self.assertEqual(central.receive(5, ms_stm), ())
        self.assertEqual(central.receive(6, ms_atm), (ack,))

    def test_clean_and_impaired_pcm_exchange(self):
        paths = ({}, dict(delay_samples=8534, gain=-0.27, noise=0.075,
                          reverse_gain=0.42, reverse_delay=3151))
        for path in paths:
            with self.subTest(path=path):
                r, c = simulate_negotiation(**path)
                self.assertEqual(r.mode, "G.dmt Annex A")
                self.assertEqual(c.mode, r.mode)
                self.assertEqual(r.negotiation.selection, AnnexA.R_ACK2 | AnnexA.ATM)
                self.assertEqual(c.negotiation.selection, r.negotiation.selection)
                self.assertTrue(r.tx.silent and c.tx.silent)
                remote_rx = [event for _, action, event in r.negotiation.trace if action == "rx"]
                central_rx = [event for _, action, event in c.negotiation.trace if action == "rx"]
                self.assertEqual(remote_rx, ["CL", "ACK(1)"])
                self.assertEqual(central_rx, ["CLR", "ACK(1)", "MS", "R-GALF2"])

    def test_negotiation_uses_the_common_transport(self):
        r, c = simulate_negotiation(
            remote_capabilities=AnnexA.R_ACK1 | AnnexA.STM | AnnexA.ATM,
            central_capabilities=AnnexA.R_ACK1 | AnnexA.R_ACK2 | AnnexA.STM,
        )
        self.assertEqual(r.negotiation.selection, AnnexA.R_ACK1 | AnnexA.STM)
        self.assertEqual(c.negotiation.selection, r.negotiation.selection)

    def test_no_common_transport_does_not_report_a_mode(self):
        with self.assertRaisesRegex(RuntimeError, "no common G.dmt Annex A mode"):
            simulate_negotiation(central_capabilities=AnnexA.R_ACK1 | AnnexA.R_ACK2 | AnnexA.STM)
