"""Set SPEEDTOUCH_ENI_DIR to enable the optional external-blob integration tests."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import unittest

TRACE = Path(__file__).with_name("trace.py")
spec = importlib.util.spec_from_file_location("speedtouch_trace", TRACE)
trace = importlib.util.module_from_spec(spec)
spec.loader.exec_module(trace)


class TestEni(unittest.TestCase):
    prefix = bytes.fromhex("880a00400000040011223344400112")
    short = bytes.fromhex("0806008000005566400112")
    start = bytes.fromhex("080400400000000114")

    def test_normal_and_short_records(self):
        self.assertEqual(trace.decode(self.prefix + self.short + self.start),
                         ([(0x4000, bytes.fromhex("11223344")), (0x8000, b"\x55\x66")], 0x4000))

    def test_rejects_truncation_and_invalid_stage_commands(self):
        for blob in (b"", self.prefix[:-1], self.prefix + self.short[:-1] + self.start,
                     self.prefix + self.start[:-1], self.prefix + self.start + b"\xff"):
            with self.subTest(blob=blob), self.assertRaises(ValueError):
                trace.decode(blob)


@unittest.skipUnless(os.getenv("SPEEDTOUCH_ENI_DIR"), "external firmware fixtures not provided")
class TestBoot(unittest.TestCase):
    def run_trace(self, prefix, *flags):
        d = Path(os.environ["SPEEDTOUCH_ENI_DIR"])
        p1 = d / (prefix + "P1.eni")
        cmd = [sys.executable, str(TRACE), str(p1)]
        if flags:
            cmd += ["--probe-board", "--stage2", str(d / (prefix + "P2.eni")), *flags]
        return subprocess.check_output(cmd, text=True, timeout=30)

    def test_strict_stops_at_first_access(self):
        for prefix, addr, pc in [("KQD6", "0x1500064", "0x44"), ("ZZZL", "0x90000064", "0x38")]:
            with self.subTest(prefix=prefix):
                out = self.run_trace(prefix)
                self.assertIn(f"address {addr}, size 4, value 0x1, PC {pc}", out)
                self.assertNotIn("HANDOFF", out)

    def test_native_handoffs_and_common_busy_wait(self):
        for prefix, entry, blocks, size, pc, addr in [
            ("KQD6", "0x4000", 1332, 662982, "0x9f624", "0x1500056"),
            ("ZZZL", "0x10000000", 1524, 758736, "0x100ab7f8", "0x90000056"),
        ]:
            with self.subTest(prefix=prefix):
                out = self.run_trace(prefix, "--count=7000000")
                self.assertIn(f"HANDOFF: {entry}, {blocks} writes, {size} byte-exact bytes", out)
                self.assertIn(f"WAIT: Thumb PC {pc}, register {addr} = 0xd6ff", out)
                if prefix == "ZZZL":
                    self.assertIn("SVC: dispatched through guest vector 0x8", out)

    def test_without_go_command_loader_remains_in_stage_one(self):
        for prefix in ("KQD6", "ZZZL"):
            with self.subTest(prefix=prefix):
                out = self.run_trace(prefix, "--no-start")
                self.assertIn("remained in stage 1", out)
                self.assertNotIn("HANDOFF", out)


if __name__ == "__main__":
    unittest.main()
