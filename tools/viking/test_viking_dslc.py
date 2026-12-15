from hashlib import sha256
from pathlib import Path
from struct import pack
import os
import unittest
import zlib

from viking_dslc import DSLC_MARKER, extract, is_dslc


def fixture():
    blob=pack('>68I',*(0x207a0000+2*i for i in range(68)))+DSLC_MARKER+b'payload'
    compressed=zlib.compress(blob)
    header=pack('>I32xII',0,len(compressed),len(blob))
    region=(header+compressed).ljust(528,b'\0')
    entries=b''.join(pack('>4sHHH6x',*x) for x in (
        (b'FACT',0,1,512),(b'LOAD',1,1,528),(b'DSLC',2,1,528)))
    table=entries.ljust(512,b'\0')+b'PCH1'+bytes(12)
    return blob,table+bytes(512)+bytes(528)+region,region

class VikingTests(unittest.TestCase):
    def test_patch_mixed_units(self):
        blob,patch,_=fixture()
        self.assertEqual(extract(patch)[::2],(1568,blob))

    def test_full_image_scan(self):
        blob,_,region=fixture()
        self.assertEqual(extract(bytes(528)+region)[::2],(528,blob))

    def test_rejects_truncation_bad_map_and_bad_stream(self):
        _,patch,_=fixture()
        for bad in (patch[:-1],patch[:36]+b'\x00\x01'+patch[38:],
                    patch[:1612]+b'\0'+patch[1613:]):
            with self.subTest(size=len(bad)),self.assertRaises(ValueError):
                extract(bad)

    def test_xtra_504g_table_shape(self):
        entries = [0x207a0000 + 2 * i for i in range(69)]
        entries[34] = 0x207b185d
        self.assertTrue(is_dslc(pack('>69I', *entries) + DSLC_MARKER))
        entries[8] |= 1
        self.assertFalse(is_dslc(pack('>69I', *entries) + DSLC_MARKER))

    @unittest.skipUnless(os.environ.get('VIKING_504G_XTRA'), 'no 504G Xtra image')
    def test_xtra_504g_archive(self):
        offset, packed, data = extract(Path(os.environ['VIKING_504G_XTRA']).read_bytes())
        self.assertEqual((offset, packed, len(data)), (0x45190, 72728, 163376))
        self.assertEqual(sha256(data).hexdigest(),
                         '0be88440181fde5171a7a368f6deb04925bf3a13a130369fc444d18526a507c4')

    @unittest.skipUnless(os.environ.get('VIKING_FIXTURES'),'no local firmware fixtures')
    def test_actual_archives(self):
        p=Path(os.environ['VIKING_FIXTURES'])
        outputs=[]
        for fname,off,size,digest in (
            ('TEPatch.bin',0x44f70,154832,'eeb6a674ffa9138d4cc10f1462d2837cf28d0b2a7a04d400d160ec519aef084b'),
            ('TEImage.bin',0x81f00,158904,'ecdd027b4b1f551f27ff4e7ea2c36c7ef34fb3b07053b5af2090179977ea2adb'),
            ('XT-TEPatch.bin',0x53680,158904,'ecdd027b4b1f551f27ff4e7ea2c36c7ef34fb3b07053b5af2090179977ea2adb'),
        ):
            with self.subTest(firmware=fname):
                o,_,data=extract((p/fname).read_bytes())
                self.assertEqual((o,len(data),sha256(data).hexdigest()),(off,size,digest))
                outputs.append(data)
        self.assertNotEqual(outputs[0],outputs[1])
        self.assertEqual(outputs[1],outputs[2])


if __name__=='__main__':
    unittest.main()
