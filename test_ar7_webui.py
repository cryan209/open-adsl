import io
import struct
import tarfile
from types import SimpleNamespace
import unittest
from unittest import mock

from tools.ar7 import driver, webui


class WebUiTests(unittest.TestCase):
    def test_only_the_alignment_choice_changes(self):
        qemu = b"\1" * 64 + webui.ALIGNMENT + b"\2" * 64
        patched = webui.allow_unaligned(qemu)
        self.assertEqual(len(patched), len(qemu))
        self.assertEqual([i for i in range(len(qemu)) if qemu[i] != patched[i]], [72, 73, 74, 75])
        self.assertEqual(struct.unpack_from("<I", patched, 72)[0], 0xD503201F)  # nop

    def test_other_emulator_builds_are_refused(self):
        for qemu in (b"", webui.ALIGNMENT * 2):
            with self.assertRaises(ValueError):
                webui.allow_unaligned(qemu)

    def test_redirected_paths_keep_the_program_layout(self):
        program = b"\0/proc/avalanche/avsar_ver\0/proc/net/dev\0/proc/ticfg/env\0"
        self.assertEqual(webui.redirect_driver_files(program),
                         b"\0/var//avalanche/avsar_ver\0/proc/net/dev\0/var//ticfg/env\0")

    def test_driver_files_report_the_line(self):
        def files(*status):
            with tarfile.open(fileobj=io.BytesIO(webui.driver_files(*status))) as tar:
                return {m.name.rsplit("_", 1)[-1]: tar.extractfile(m).read().decode()
                        for m in tar if m.isfile()}
        idle = files()
        self.assertEqual(idle["training"].split("\n")[0], "IDLE")
        self.assertIn("\tUS Connection Rate:\t0\tDS Connection Rate:\t0\n", idle["stats"])
        self.assertIn("ADSL_G.dmt\t\t\t0x3\n", idle["schemes"])
        self.assertEqual(idle["table"], "")
        connected = files(dict(
            state="SHOWTIME", down_rate=3072, up_rate=1056, down_margin=9.5, up_margin=8, mode=2, failures=1,
            down_attenuation=57.0, up_attenuation=23.5, down_interleaved=dict(crc=3), down_cells=dict(good=2)))
        self.assertEqual(connected["training"], "SHOWTIME\n0\nfailTrains=1\n")
        for text in ("\tUS Connection Rate:\t1056\tDS Connection Rate:\t3072\n",
                     "\tDS Line Attenuation:\t57\tDS Margin:\t\t9\n",
                     "\tUS Line Attenuation:\t23\tUS Margin:\t\t8\n", "\tDS Payload:\t\t96\n",
                     "\tTrained Mode:\t\t3\t", "[Downstream (RX) Interleave path]\n\tCRC: \t3\t"):
            self.assertIn(text, connected["stats"])


class DriverTests(unittest.TestCase):
    """The driver's reading, over a memory laid out as in the AU firmware."""

    def setUp(self):
        self.memory, pointers = {}, {}
        for i, index in enumerate((2, 3, 6, 7, 11, 13, 14)):
            pointers[index] = 0x80001000 + 0x100 * i
            self.put(0x80000100 + 4 * index, pointers[index])
        self.at = pointers
        self.cpu = SimpleNamespace(image=None, guest_byte=self.memory.get)
        self.driver = driver.Driver()

    def put(self, address, value, size=4):
        self.memory.update((address + i, b) for i, b in enumerate(value.to_bytes(size, "little")))

    def read(self):
        with mock.patch.object(driver, "inspect", return_value=SimpleNamespace(interface=0x80000100)):
            return self.driver.read(self.cpu)

    def test_state_follows_the_firmware_bits(self):
        self.assertEqual(self.read()["state"], "ACTREQ")
        for first, second, state in ((2, 0, "QUIET1"), (0x10, 0, "IDLE"), (0x200, 0, "INIT"),
                                     (0, 0x20000000, "SHOWTIME"), (1, 0, "ACTREQ")):
            self.put(self.at[2], first)
            self.put(self.at[2] + 4, second)
            self.assertEqual(self.read()["state"], state)

    def test_rates_need_cell_sync(self):
        agreed = self.at[3]
        self.put(agreed + 0x12, 0x21, 1)                    # Upstream option 1, downstream option 2.
        self.put(agreed + 0x44 + 17, 33, 1)
        self.put(agreed + 0x44 + 30 + 10, 0x10, 1)
        self.put(agreed + 0x44 + 30 + 21, 0x80, 1)          # Ninth bit of the downstream rate.
        self.assertNotIn("down_rate", self.read())
        self.driver.message(bytes((0x12, 0, 0, 0)))
        status = self.read()
        self.assertEqual((status["state"], status["down_rate"], status["up_rate"], status["path"]),
                         ("SHOWTIME", 32 * 0x110, 1056, 1))
        self.driver.message(bytes((0x13, 0, 0, 0)))
        self.assertNotIn("down_rate", self.read())
        self.driver.message(bytes((0, 0, 0x74, 0)))
        self.assertEqual(self.read()["failures"], 1)

    def test_margin_is_signed(self):
        self.put(self.at[11] + 0x74, 0xF372, 2)
        status = self.read()
        self.assertEqual((status["down_attenuation"], status["down_margin"]), (57.0, -6.5))


if __name__ == "__main__":
    unittest.main()
