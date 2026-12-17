import unittest
from struct import pack, unpack
from zlib import crc32

from tools.nokia_d50.adi_flash import parse


def sample(addresses):
    return (pack(">H", len(addresses))
            + b"".join(pack(">I", addr) + bytes(range(256)) for addr in addresses)
            + b"\x03\x00\x00\xfc" + bytes(6))


class UpgradeTests(unittest.TestCase):
    def test_round_trip_keeps_sparse_transfer_order(self):
        raw = sample((0, 0x400, 0x100))
        upgrade = parse(raw)
        self.assertEqual([s.address for s in upgrade.sectors], [0, 0x400, 0x100])
        self.assertEqual(upgrade.serialize(), raw)

    def test_stream_envelope_and_short_last_message(self):
        frames = tuple(parse(sample((0x200,))).mailbox_frames())
        self.assertEqual(len(frames), 21)
        self.assertTrue(all(len(frame) == 16 for frame in frames))
        self.assertEqual(unpack(">HHHIHI", frames[0]),
                         (0x535c, 0x4310, 0, 0x200, 0, crc32(bytes(range(256)))))
        self.assertEqual(b"".join(f[2:] for f in frames[1:-2]) + frames[-2][2:6],
                         bytes(range(256)))
        self.assertEqual(frames[-2][6:], bytes(10))
        self.assertEqual(frames[-1], bytes.fromhex("535c42100000000000000000030000fc"))

    def test_rejects_malformed_input(self):
        for invalid in (b"", sample((0,))[:240], sample((0, 0)),
                        sample((1,)), sample((0,))[:-1] + b"\x01"):
            with self.subTest(length=len(invalid)), self.assertRaises(ValueError):
                parse(invalid)
