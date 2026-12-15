import hashlib
import lzma
import os
from pathlib import Path
from struct import pack, pack_into
import unittest

from tools.ar7.squashfs_v1 import SquashV1, get_file


def lz(data):
    filters = [dict(id=lzma.FILTER_LZMA1, dict_size=32768, lc=3, lp=0, pb=2)]
    return pack('<IBI',len(data),0x5d,32768)+lzma.compress(data,format=lzma.FORMAT_RAW,filters=filters)

def fixture():
    body=b'TIDSL'+bytes(range(64))
    file=lz(body)
    dirs=pack('<IHB',0,(2<<13)|14,11)+b'ar0700xx.bin'
    root=pack('<HBII',1,0,len(dirs),0)+bytes(3)
    entry=pack('<HBIIIH',2,0,0,51,len(body),len(file))
    meta=lz(root+entry)
    ioff=51+len(file)
    doff=ioff+2+len(meta)
    uid=doff+2+len(dirs)
    h=bytearray(51)
    pack_into('<4s6I4H',h,0,b'hsqs',2,uid+4,uid,0,ioff,doff,1,0,32768,15)
    return bytes(h)+file+pack('<H',len(meta))+meta+pack('<H',0x8000|len(dirs))+dirs+bytes(4),body

class SquashV1Tests(unittest.TestCase):
    def test_reads_prefixed_lzma_and_raw_directory(self):
        disk, body=fixture()
        self.assertEqual(get_file(bytes(4096)+disk,'/ar0700xx.bin'),body)
        self.assertEqual(get_file(bytes(9)+disk,'/ar0700xx.bin',9),body)

    def test_rejects_invalid_paths_and_truncation(self):
        disk,_=fixture()
        with self.assertRaisesRegex(ValueError,'invalid member path'):
            get_file(disk,'/../ar0700xx.bin')
        with self.assertRaisesRegex(ValueError,'not found'):
            get_file(disk,'/notfound')
        with self.assertRaisesRegex(ValueError,'superblock'):
            SquashV1(disk[:-1],0)
        for malformed in (b'not-image', bytes(4096)+b'not-filesystem'):
            with self.assertRaisesRegex(ValueError,'page-aligned'):
                get_file(malformed)

    @unittest.skipUnless(os.environ.get('AR7_SQFS_FIXTURES'),'no local router firmware')
    def test_original_router_images(self):
        root=Path(os.environ['AR7_SQFS_FIXTURES'])
        result={}
        for profile,pattern,size,digest in (
            ('NZ Gen I','nz-v3.img',361898,'1587329eb132e13506877dea3716fafae182a3a10d45a957e32a48dc054a3e15'),
            ('AU Mar 2007 Gen II','au-old-out/Applications/*singleimage*',356930,'7b5b420c15b7875c417bf44d588f1d76371afa0fe2376da64d5f127c87ed5b2e'),
            ('AU Dec 2008 Gen II','au-new-out/Applications/*singleimage*',385738,'6d9aac313ed507edfd1b1bf3f673f6e6c45f49177cf61260f0605846af77cfec'),
            ('NZ Dec 2008 Gen II','nz-new-out/Applications/*singleimage*',385738,'6d9aac313ed507edfd1b1bf3f673f6e6c45f49177cf61260f0605846af77cfec'),
        ):
            with self.subTest(profile=profile):
                data=get_file(next(root.glob(pattern)).read_bytes())
                self.assertEqual(data[:5],b'TIDSL')
                self.assertEqual(len(data),size)
                self.assertEqual(hashlib.sha256(data).hexdigest(),digest)
                result[profile]=data
        self.assertEqual(result['AU Dec 2008 Gen II'],result['NZ Dec 2008 Gen II'])

if __name__ == '__main__':
    unittest.main()
