"""Synthetic FRITZ!Box spectra, including legacy numeric strings."""
import json
import unittest

import fritz_dsl
import test_openwrt_dsl
import openwrt_dsl


class SpectrumTests(unittest.TestCase):
    def setUp(self):
        self.port = dict(BIT_BANDCONFIG=[dict(FIRST=" 6", LAST="31 ")], PILOT="64",
                         TONES_PER_BAT_VALUE="1", TONES_PER_SNR_VALUE=1,
                         ACT_BIT_VALUES=[0]*256, ACT_SNR_VALUES=[0]*256)
        for i in (10, 11, 33):
            self.port["ACT_BIT_VALUES"][i] = "5"
        self.port["ACT_SNR_VALUES"][10] = "64"
        self.port["ACT_SNR_VALUES"][33] = 53

    def legacy(self):
        return json.dumps(dict(port=[self.port]))

    def test_equivalent_openwrt_and_fritz_measurements(self):
        test_openwrt_dsl.SnapshotTests.setUpClass()
        expected = openwrt_dsl.compare(test_openwrt_dsl.SnapshotTests.raw)["upstream"]
        expected.pop("net_bps")
        report = fritz_dsl.compare(self.legacy(), "A")
        self.assertEqual(report["upstream"], expected)
        self.assertEqual(report["downstream"]["tones"][0]["snr_db"], 26.5)

    def test_go_dsl_annex_b(self):
        self.port.update(BIT_US_BANDCONFIG=[dict(FIRST=10, LAST=63)], PILOT_VALUES=[96])
        del self.port["BIT_BANDCONFIG"]
        self.port["ACT_BIT_VALUES"][65] = 4
        self.port["ACT_SNR_VALUES"][65] = 60
        raw = json.dumps(dict(data=dict(ports=[dict(us=self.port)])))
        report = fritz_dsl.compare("////// DSL Spectrum\n\n"+raw+"\n////// Other\n", "B")
        self.assertEqual(report["upstream"]["active_tones"], 3)
        self.assertEqual(report["downstream"]["tones"][0]["tone"], 65)

    def test_reject_ambiguous_or_invalid_data(self):
        for key, value in (("TONES_PER_SNR_VALUE", 2), ("MAX_BAT_TONE", 512),
                           ("BIT_BANDCONFIG", []), ("PILOT", 96),
                           ("ACT_BIT_VALUES", [0]*255), ("ACT_SNR_VALUES", [True]*256)):
            port = dict(self.port, **{key: value})
            with self.subTest(key=key), self.assertRaises(ValueError):
                fritz_dsl.compare(json.dumps(dict(port=[port])), "A")
