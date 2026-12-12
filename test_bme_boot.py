import os
import unittest

import bme_boot

PINNED = os.getenv("OPEN_ADSL_XTENSA_TEST")


class FormatTests(unittest.TestCase):
    def test_printf_conversions(self):
        self.assertEqual(bme_boot.cformat("p%d %x %08x %c %p %%", [0xffffffff, 255, 0x1234, 65, 16]),
                         "p-1 ff 00001234 A 0x10 %")
        self.assertEqual(bme_boot.cformat("%u %5d|", [7, 3]), "7     3|")

    def test_strings_come_from_the_image(self):
        data = bytes(16) + b"hello\0"
        self.assertEqual(bme_boot.string_at(bme_boot.LOAD + 16, data), "hello")
        self.assertIsNone(bme_boot.string_at(bme_boot.LOAD - 4, data))


class PayloadTests(unittest.TestCase):
    def test_bring_up_payloads(self):
        info = bme_boot.system_info(psd_mask=3, ports=2)
        self.assertEqual((len(info), info[61], info[62]), (88, 3, 2))
        prov = bme_boot.provisioning()
        self.assertEqual(len(prov), 130)
        self.assertEqual((prov[2:6], prov[79], prov[124]), (b"\0\0\0\1", 0x11, 1))


@unittest.skipUnless(PINNED, "requires AVM image and QEMU")
class LineTests(unittest.TestCase):
    def test_enable_starts_g_hs(self):
        with bme_boot.Boot() as boot:
            self.assertEqual(boot.run(120, ticks=150)[0], "ticks")
            statuses = boot.start_line()
            self.assertEqual(statuses["system info"], bme_boot.OK)
            self.assertEqual(statuses["provision"], bme_boot.OK)
            self.assertEqual(boot.word(0x4018ff74), 1)        # Port 0 enabled.
            self.assertEqual(boot.run(120, ticks=boot.events["timer0"] + 30)[0], "ticks")
            text = [t for _, t in boot.log()]
            # System info loads the FMC and DMC microcode engines.
            self.assertTrue(any(t.startswith("loading FMC") for t in text))
            self.assertTrue(any(t.startswith("loading DMC") for t in text))
            self.assertIn("xdslProvImportDb(VTU_R) PILOTS = 360 520 700 800", text)
            self.assertTrue(any("XDSL_PROTO_GHS_IDLE" in t for t in text))
            self.assertIn("0 : Try Normal GHS 1:fffff7ff", text)
            self.assertFalse(any("shut down" in t for t in text))


@unittest.skipUnless(PINNED, "requires AVM image")
class ImageTests(unittest.TestCase):
    def test_copy_table(self):
        table = bme_boot.copy_table()
        self.assertEqual(len(table), 14)
        self.assertEqual(table[8], (0x40005000, bme_boot.WINDOW_VECTORS, 384))
        self.assertEqual(table[-1], (0x60020000, 0x19876c, 16314))

    def test_emulated_sites(self):
        intregs, ccompare = bme_boot.sites()
        self.assertEqual(len(intregs), 33)
        self.assertEqual(intregs[0x60023f7e], "rsr a2, interrupt")
        self.assertEqual(sorted(ccompare.values()), [0, 0, 0, 1])
        rfue = {a for a, _ in bme_boot.scan("rfue")}
        self.assertTrue(set(bme_boot.RFUE) <= rfue)


@unittest.skipUnless(PINNED, "requires AVM image and QEMU")
class BootTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.boot = bme_boot.Boot()
        cls.stop = cls.boot.run(seconds=120, ticks=150)
        cls.text = [text for _, text in cls.boot.log()]

    @classmethod
    def tearDownClass(cls):
        cls.boot.close()

    def test_runs_past_the_watchdog_on_its_own_tick(self):
        # The symbol watchdog raised errno 17 at tick 119 without the counter.
        self.assertEqual(self.stop[0], "ticks", self.stop)
        self.assertGreaterEqual(self.boot.events["timer0"], 150)
        self.assertFalse(any("shut down" in t for t in self.text), self.text)

    def test_consoles_and_log(self):
        self.assertEqual(self.boot.console[0xe00a0000], b"Application Init\r\n")
        self.assertEqual(self.boot.console[0xe00a2000], b"Trace console init\r\n")
        self.assertIn("RxConst: DS Sample/Sync:4096 Tones:2048", self.text)
        self.assertTrue(any(t.startswith("HPI: Init rxTaskID") for t in self.text))
        self.assertIn("initBME : slicer task creation ... done.", self.text)

    def test_afe_identified(self):
        # Without the AFE port the driver timed out and shut down, errno 307.
        self.assertIn(" AFE Version = 0xf1", self.text)
        self.assertEqual(self.boot.afe[3], 0x40000)

    def test_host_messages(self):
        boot = self.boot
        boot.receive()                       # Posted during boot.
        version = boot.request(0, 0, 198, ctag=5)[-1]
        self.assertEqual(version[:6], bytes([0, 0, 198, 0x01, 5, len(version) - 6]))
        self.assertTrue(version[6:].startswith(b"Firmware-VTU-R:9.5.10.8.ENGIKF6850"))
        self.assertIn(b"IFE<num:Dev.Rev> <0:241.0>", version)
        self.assertEqual(boot.request(0, 0, 7, ctag=6)[-1], bytes([0, 0, 7, 0x89, 6, 0]))
        self.assertEqual(boot.request(0, 0, 3, ctag=7)[-1], bytes([0, 0, 3, 0x88, 7, 0]))
        executed = [t for _, t in boot.log() if "API: Executing" in t]
        self.assertEqual(executed, [])        # HPI debug logging is off by default.

    def test_interrupt_map(self):
        # Timers 0 and 1, the DMA engine, bit 9 and the eight channels 20-27.
        self.assertEqual(self.boot.venable, 0xff00303)
        self.assertEqual(self.boot.mmio[0xe0008194], 0xc0de)


if __name__ == "__main__":
    unittest.main()
