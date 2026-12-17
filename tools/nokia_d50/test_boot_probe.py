import unittest

from tools.nokia_d50.adi_flash import Sector, Upgrade
from tools.nokia_d50.boot_probe import probe


def synthetic(words):
    data = b"".join(word.to_bytes(3, "big") for word in words)
    return Upgrade((Sector(0, data.ljust(256, b"\x00")),), b"\x00" * 4, b"")


def immediate(v):
    return 0x400000 | v << 4


def store(addr):
    return 0x900000 | addr << 4


def setup(src, dst, ctrl, count):
    return [op for a, v in zip((0x3fe2, 0x3fe1, 0x3fe3, 0x3fe4), (src, dst, ctrl, count))
            for op in (immediate(v), store(a))]


class BootProbeTests(unittest.TestCase):
    def test_context_reset_executes_the_replacement_reset_vector(self):
        words = setup(96, 0, 8, 1)
        words += [0] * (32 - len(words)) + [0xabcdef]
        log, stop = probe(synthetic(words))
        self.assertIn("PM:0007 BDMA context reset -> PM:0000", log)
        self.assertEqual(stop, "PM:0000: unsupported instruction abcdef")

    def test_missing_flash_stops_instead_of_inventing_data(self):
        words = setup(255, 0, 8, 1)
        log, stop = probe(synthetic(words))
        self.assertEqual(stop, "PM:0007: unmapped flash byte 0x100")
        self.assertFalse(any("context reset" in line for line in log))

    def test_reset_irq_is_cleared_then_later_dma_can_wake_idle(self):
        words = setup(96, 32, 0, 1) + [0x3c008c, 0, 0x3c0083, 0x028000, 0x18020f]
        words += [0] * (28 - len(words)) + [0x0a001f, 0, 0, 0, 0xabcdef]
        log, stop = probe(synthetic(words))
        self.assertIn("PM:000b IDLE -> BDMA vector PM:001c", log)
        self.assertEqual(stop, "PM:0020: unsupported instruction abcdef")

    def test_core_setup_does_not_seed_uninitialised_data_ram(self):
        # CALL PM:0004; there, configure integer mode and ICNTL, then RTS.
        image = synthetic([0x1c004f, 0x800011, 0, 0,
                           0x0c3000, 0x3c0174, 0x0a000f])
        log, stop = probe(image)
        self.assertIn("PM:0004 integer multiply mode enabled", log)
        self.assertIn("PM:0005 ICNTL=0017", log)
        self.assertEqual(stop, "PM:0001: unmodelled DM read 0001")

    def test_saved_call_address_is_popped_once(self):
        image = synthetic([0x1c004f, 0, 0, 0, 0x0d03cf, 0x0a000f])
        log, stop = probe(image)
        self.assertIn("PM:0000 CALL -> PM:0004", log)
        self.assertEqual(stop, "PM:0005: RTS with no modelled call")
