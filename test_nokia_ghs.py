from importlib.util import find_spec
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import ghs_negotiation as g

ROM_DIR = os.environ.get("NOKIA_ROM_DIR")
HAVE_UC = find_spec("unicorn") is not None


@unittest.skipUnless(ROM_DIR and HAVE_UC, "requires archived fixtures and Unicorn")
class NokiaNativeHandshakeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tools.nokia.ghs import late_slot1
        cls.image = late_slot1((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes())

    def test_transaction_with_bench_atu_c(self):
        from tools.nokia.ghs import transaction
        trace, bench, _ = transaction(self.image)
        self.assertEqual([(s, o.hex()) for s, o in trace], [
            ("nokia", "0301000000000000000080808489d2ca"),
            ("bench", "0201000000000000000080808481d3"),
            ("nokia", "1001"),
            ("nokia", "000180808081d2"),
            ("bench", "1001"),
        ])
        self.assertEqual(bench.state, "wait_cleardown")
        self.assertEqual(bench.selection, g.AnnexA.R_ACK2 | g.AnnexA.ATM)

    def test_native_messages_over_noisy_pcm_through_cleardown(self):
        from ghs import FS
        from tools.nokia.ghs import Configuration, pcm_transaction

        remote, central = pcm_transaction(
            self.image, config=Configuration(tx_nsif=True),
            delay_samples=8534, reverse_delay=8645, gain=-0.33,
            reverse_gain=0.42, noise=0.075,
        )
        self.assertEqual(remote.mode, "G.dmt Annex A")
        self.assertEqual(remote.negotiation.selection, g.AnnexA.R_ACK2 | g.AnnexA.ATM)
        self.assertEqual(remote.negotiation.selection, central.negotiation.selection)
        self.assertEqual(remote.epoch_samples, central.epoch_samples)
        self.assertLess(remote.epoch_samples, 2 * FS)
        self.assertEqual([(side, msg.hex()) for side, msg in remote.negotiation.octets], [
            ("nokia", "03010000000000000000c0808489d2ca010e0f00414c434281890103c00103c0"),
            ("bench", "0201000000000000000080808481d3"),
            ("nokia", "1001"),
            ("nokia", "000180808081d2"),
            ("bench", "1001"),
        ])
        self.assertEqual([(action, event) for _, action, event in central.negotiation.trace], [
            ("rx", "CLR"), ("queue", "CL"), ("rx", "ACK(1)"), ("rx", "MS"),
            ("queue", "ACK(1)"), ("rx", "R-GALF2"), ("local", "cleardown complete"),
        ])
        self.assertTrue(remote.tx.silent and central.tx.silent)

    def test_wire_damage_prevents_native_pcm_selection(self):
        from ghs import frame
        from ghs_pcm import NegotiationTimeout
        from tools.nokia.ghs import pcm_transaction

        def damaged_ms(segment):
            wire = bytearray(frame(segment))
            if segment[0] == g.Message.MS:
                wire[4] ^= 1  # Damage revision octet after FCS has been generated.
            return bytes(wire)

        with patch("ghs_pcm.frame", side_effect=damaged_ms):
            with self.assertRaisesRegex(NegotiationTimeout,
                                        "remote=wait_selection_ack, central=wait_ms"):
                pcm_transaction(self.image)

    def test_non_standard_field_sets_identification_bit(self):
        from tools.nokia.ghs import Configuration, NativeHandshake
        clr = NativeHandshake(self.image, Configuration(tx_nsif=True)).compose("CLR")
        self.assertEqual(clr.hex(), "03010000000000000000c08084" "89d2ca"
                         "010e0f00414c4342818901" "03c00103c0")
        self.assertEqual(g.decode_modes(clr), (g.Message.CLR, {"A": g.AnnexA.R_ACK2 | g.AnnexA.ATM}))

    def test_no_common_transport_gives_empty_ms(self):
        from tools.nokia.ghs import transaction
        A = g.AnnexA
        trace, bench, _ = transaction(self.image, A.R_ACK1 | A.R_ACK2 | A.STM)
        self.assertEqual(trace[3][1].hex(), "0001808080" "80")
        self.assertEqual(bench.selection, A(0))

    def test_configuration_selects_standards(self):
        from tools.nokia.ghs import Configuration, NativeHandshake
        dmt = NativeHandshake(self.image, Configuration(lite=False)).compose("CLR")
        lite = NativeHandshake(self.image, Configuration(dmt=False)).compose("CLR")
        self.assertEqual(dmt[13:].hex(), "81d2")
        self.assertEqual(lite[13:].hex(), "88ca")


if __name__ == "__main__":
    unittest.main()
