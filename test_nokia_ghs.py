from importlib.util import find_spec
import os
from pathlib import Path
import unittest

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
