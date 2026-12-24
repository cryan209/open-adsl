"""The 502T bench's model of the AR7's Reed-Solomon decoder. No firmware needed."""

import random
import unittest
from types import SimpleNamespace

import rs
from tools.ar7 import corrector

BUFFER = 0x8000ECA8
START = [(0, corrector.POINTER, BUFFER), (0, 0x02010044, 0x1D), (0, corrector.CONTROL, 0x20E3)]


class CorrectorTests(unittest.TestCase):
    def setUp(self):
        self.ram = {}
        self.cpu = SimpleNamespace(irq_status={}, guest_byte=self.ram.get)
        self.unit = corrector.Corrector()
        self.unit.attach(self.cpu)
        message = random.Random(1).randbytes(97)        # Sync byte and 96 of payload.
        self.word = message + rs.encode(message, 16)

    def read(self, address):
        return self.cpu.irq_status[address](self.cpu)

    def decode(self, errors):
        damaged = bytearray(self.word)
        for at, value in errors:
            damaged[at] ^= value
        self.ram.update((BUFFER + i, b) for i, b in enumerate(damaged))
        self.unit.service(self.cpu, START)
        return damaged

    def test_corrections_as_the_firmware_applies_them(self):
        """The loop at 0x1c4e4: count, then position and value bytes 24 apart."""
        for errors in ([], [(91, 64)], [(0, 1), (3, 200), (50, 7), (96, 9), (97, 80), (112, 255), (60, 2), (61, 3)]):
            damaged = self.decode(errors)
            status = self.read(corrector.STATUS)
            self.assertEqual((status & 3, status >> 16), (0, len(errors)))
            for i in range(status >> 16):
                damaged[self.read(corrector.POSITIONS + i)] ^= self.read(corrector.VALUES + i)
            self.assertEqual(bytes(damaged), self.word)
        self.assertEqual((self.unit.corrected, self.unit.failed), (2, 0))

    def test_a_codeword_beyond_repair(self):
        self.decode([(i, 1 + i) for i in range(20)])
        self.assertEqual(self.read(corrector.STATUS), corrector.FAILED)
        self.assertEqual((self.unit.corrected, self.unit.failed), (0, 1))

    def test_nothing_happens_without_the_start_bit(self):
        self.unit.service(self.cpu, [(0, corrector.POINTER, BUFFER), (0, corrector.CONTROL, 0x20E2)])
        self.assertEqual(self.read(corrector.STATUS), 0)

    def test_unwritten_memory_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "unknown byte"):
            self.unit.service(self.cpu, START)


if __name__ == "__main__":
    unittest.main()
