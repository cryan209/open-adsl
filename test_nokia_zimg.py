from bz2 import compress
from hashlib import sha256
import os
from pathlib import Path
from struct import pack_into
import unittest

from tools.nokia.zimg import unpack_zimg


def fixture():
    content = b"PowerPC test image" * 10
    compressed = compress(content)
    header = bytearray(0x200)
    header[8:12] = b"ZIMG"
    header[0xa0:0xac] = b"Gx1x2230.R04"
    pack_into(">6I", header, 0x80, 0x270000, 0x270104, len(header), len(compressed), len(content), 0x100)
    return bytes(header) + compressed, content


class NokiaImageTests(unittest.TestCase):
    def test_valid_stream(self):
        wrapped, raw = fixture()
        app = unpack_zimg(wrapped)
        self.assertEqual((app.version, app.load_base, app.entry, app.payload),
                         ("Gx1x2230.R04", 0x270000, 0x270104, raw))

    def test_bad_lengths_and_payload(self):
        image, _ = fixture()
        for candidate in (image[:-1], image + b"x", image[:0x205] + b"x" + image[0x206:]):
            with self.subTest(), self.assertRaises(ValueError):
                unpack_zimg(candidate)

    @unittest.skipUnless(os.environ.get("NOKIA_ROM_DIR"), "archived images not provided")
    def test_eight_archive_images(self):
        files = sorted(Path(os.environ["NOKIA_ROM_DIR"]).glob("*Gx1x*"))
        self.assertEqual(len(files), 8)
        for file in files:
            with self.subTest(file=file.name):
                app = unpack_zimg(file.read_bytes())
                self.assertRegex(file.name, app.version.replace(".", r"\."))
                self.assertIn(b"Sachem device", app.payload)
                if app.version == "Gx1x2230.R04":
                    self.assertEqual(len(app.payload), 2789784)
                    self.assertEqual(sha256(app.payload).hexdigest(),
                                     "1dbf016894df75e750457c133651456bad133ebd315520ff7faee54f45b31174")


if __name__ == "__main__":
    unittest.main()
