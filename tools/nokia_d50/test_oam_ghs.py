"""Opt-in regression with the DMT8A4 ARM firmware."""
import os
import unittest
from pathlib import Path

from ghs_negotiation import AnnexA


@unittest.skipUnless(os.getenv("D50_OAM"), "set D50_OAM to dmt8a4oa.stm")
class OamTests(unittest.TestCase):
    clr = bytes.fromhex("0301000000000000000080808489d2ca")
    ms = bytes.fromhex("000180808081d2")

    def setUp(self):
        from .oam_ghs import OamTransaction
        self.oam = OamTransaction(Path(os.environ["D50_OAM"]).read_bytes())
        self.oam.start(0)

    def test_r04(self):
        cl, = self.oam.receive(1, self.clr)
        self.assertEqual(cl.hex(), "02010000000000000000c0808481d3010bb500545354430703320007")
        self.assertEqual(self.oam.receive(2, b"\x10\x01"), ())
        self.assertEqual(self.oam.receive(3, self.ms), (b"\x10\x01",))
        self.assertEqual(self.oam.selection, AnnexA.ATM | AnnexA.R_ACK2)
        self.assertEqual([item[2] for item in self.oam.trace], [3, 0, 13])

    def test_premature_selection(self):
        self.assertEqual(self.oam.receive(1, self.ms), (b"\x37\x01",))
        self.assertFalse(self.oam.selection)

    @unittest.skipUnless(os.getenv("D50_STM"), "set D50_STM to dmt8a4co.stm")
    def test_crc_error_handoff(self):
        from ghs import frame
        from ghs_pcm import Signal, Transmitter
        from .dsp_probe import Probe, parse
        probe = Probe(parse(Path(os.environ["D50_STM"]).read_bytes()))
        self.oam.attach_dsp(probe)
        tx = Transmitter("r")
        bad = bytearray(frame(b"\x10\x01"))
        bad[-4] ^= 1
        received = []
        for n in range(1300):
            if n == 600:
                tx.pending.extend(bad)
            _, segment = probe.receive(tx.emit(Signal.R_TONE if n < 130 else Signal.R_FLAG))
            if segment is not None:
                received.append((segment, self.oam.receive(n, segment)))
        self.assertEqual(received, [(b"\xf0", (b"\x20\x01",))])
        self.assertFalse(self.oam.selection)
