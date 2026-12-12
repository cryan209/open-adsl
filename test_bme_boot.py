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

    def test_interrupt_map(self):
        # Timers 0 and 1, the DMA engine, bit 9 and the eight channels 20-27.
        self.assertEqual(self.boot.venable, 0xff00303)
        self.assertEqual(self.boot.mmio[0xe0008194], 0xc0de)


if __name__ == "__main__":
    unittest.main()
