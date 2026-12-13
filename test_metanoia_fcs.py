"""Opt-in-by-availability checks of the native Metanoia FCS stream."""
from pathlib import Path
import unittest

import ptm_tc
from tools.metanoia.link import FirmwareFCS

ROOT = Path(__file__).parent / 'specs/pdfs/dsl-co'
RUNNER = ROOT / 'metanoia-local/metaFcs'
AWARD = ROOT / 'metanoia-local/award.b'
XENOS = ROOT / 'public-archives/planet-xenos-v1416c4-firmware_package.b'


@unittest.skipUnless(RUNNER.is_file(), 'local metaFcs required')
class NativeChecksums(unittest.TestCase):
    def check_stream(self, package, role):
        packets = [b'123456789', bytes(range(256)), b'', b'\xff' * 1518, b'123456789']
        endpoint = FirmwareFCS(RUNNER, package.read_bytes(), role)
        with endpoint:
            proc = endpoint.proc
            for packet in packets:
                self.assertEqual(endpoint(packet), ptm_tc.fcs(packet))
                self.assertIs(endpoint.proc, proc)
            self.assertEqual(endpoint.sizes, list(map(len, packets)))
            self.assertIsNone(proc.poll())
        self.assertEqual(proc.returncode, 0)

    @unittest.skipUnless(AWARD.is_file(), 'local Award image required')
    def test_award_ot_and_rt(self):
        for role in ('ot', 'rt'):
            with self.subTest(role=role):
                self.check_stream(AWARD, role)

    @unittest.skipUnless(XENOS.is_file(), 'local Xenos image required')
    def test_xenos_ot(self):
        self.check_stream(XENOS, 'ot')
