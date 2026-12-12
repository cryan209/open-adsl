"""Synthetic CPE pipe responses and end-to-end collector tests."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import openwrt_dsl as modem


class SnapshotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as folder:
            pipe = Path(folder) / "dsl_cpe_pipe.sh"
            pipe.write_text("""#!/bin/sh
printf 'nReturn=0 '
case "$1" in
lsg) echo 'nLineState=0x801' ;;
g997xtusesg) echo 'XTSE1=0x04 XTSE2=00 XTSE3=00 XTSE4=00 XTSE5=00 XTSE6=00 XTSE7=00 XTSE8=00' ;;
g997csg) echo "ActualNetDataRate=${3}512000" ;;
g997bansg|g997sansg)
    if [ "$2" = 0 ]; then n=32; else n=256; fi
    printf 'nNumData=%d nData=' "$n"
    i=0
    while [ "$i" -lt "$n" ]; do
        value=00
        if [ "$i" = 10 ] || [ "$i" = 11 ]; then
            value=05
            if [ "$1" = g997sansg ]; then
                if [ "$i" = 10 ]; then value=80; else value=ff; fi
            fi
        fi
        printf '%s ' "$value"
        i=$((i+1))
    done
    echo ;;
*) exit 1 ;;
esac
""")
            pipe.chmod(0o700)
            cls.raw = subprocess.check_output(["sh", "openwrt_dsl.sh"], text=True,
                                              env=dict(os.environ, PATH=folder+":"+os.environ["PATH"]))

    def test_collector_and_estimate(self):
        info = modem.compare(self.raw)
        self.assertEqual(info["annex"], "A")
        self.assertEqual(info["upstream"]["net_bps"], 512000)
        self.assertEqual(info["downstream"]["net_bps"], 1512000)
        self.assertEqual(info["downstream"]["tones"],
                         [dict(tone=10, snr_db=32, modem=5, estimate=5)])
        self.assertEqual(info["upstream"]["unavailable"], 1)

    def test_refuse_unsynced_other_standards_and_partial_arrays(self):
        for old, new in (("0x801", "0x800"), ("XTSE3=00", "XTSE3=04"),
                         ("nNumData=32", "nNumData=31"), ("XTSE1=0x04", "XTSE1=0x10")):
            with self.subTest(old=old), self.assertRaises(ValueError):
                modem.compare(self.raw.replace(old, new, 1))

    def test_missing_optional_data_is_not_a_zero_measurement(self):
        raw = self.raw.replace("G997_SnrAllocationNscShort_US", "unavailable")
        self.assertIn("no complete", modem.compare(raw)["upstream"]["comparison"])

    def test_annex_b_single_status_with_legacy_fields(self):
        raw = self.raw.split(" # FinalMode")[0].rsplit("\n", 1)[0]
        raw = raw.replace("XTSE1=0x04", "XTSE1=0x20").replace("XTSE", "ATSE")
        raw = raw.replace("ActualNetDataRate", "ActualDataRate")
        raw = raw.replace("nNumData=32 nData=", "nNumData=64 nData=" + "00 "*32)
        report = modem.compare(raw, margin=9, trellis=True)
        self.assertEqual(report["annex"], "B")
        self.assertTrue(report["overlap"])
        self.assertEqual(report["upstream"]["tones"][0]["tone"], 42)
        self.assertEqual(report["downstream"]["net_bps"], 1512000)

    def test_rate_only_and_inconsistent_final_status(self):
        raw = self.raw.replace("G997_BitAllocationNscShort_US", "unavailable")
        self.assertEqual(modem.compare(raw)["upstream"],
                         dict(net_bps=512000, comparison="no bit allocation"))
        for old, new in (("FinalMode", "missing"), ("FinalLineState", "missing"),
                         ("0x801", "0x800"), ("XTSE1=0x04", "XTSE1=0x08")):
            with self.subTest(old=old), self.assertRaises(ValueError):
                modem.compare(new.join(self.raw.rsplit(old, 1)))
