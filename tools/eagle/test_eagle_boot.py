import contextlib
from hashlib import sha256
import io
import os
from pathlib import Path
from struct import pack
import unittest

from eagle_boot import execute
from eagle_image import boot_memory, dsp_image, program_payload, usb_image


class EagleTests(unittest.TestCase):
    def test_pm_padding(self):
        payload=bytes(range(63))
        self.assertEqual(program_payload(payload+b'\xff'+b'ABC'),payload+b'ABC')
        with self.assertRaisesRegex(ValueError,'framing'):
            program_payload(payload+b'\x00')

    def test_dsp_format_and_upload(self):
        blocks=[(0x4005,b'\xca\xfe'), (0,b'\x0c\x00\x0c')]
        image=b'\x01'+pack('<I',5)+b'\x02'+b''.join(
            pack('<HH',a,len(v))+v for a,v in blocks)
        self.assertEqual(dsp_image(image),(1,{0:blocks}))
        pm,dm,wire=boot_memory(blocks)
        self.assertEqual(pm,{0:0x0c000c})
        self.assertEqual(dm,{5:0xcafe})
        self.assertEqual(wire[:12],pack('<6H',0xabcd,0x4005,2,0x8000,0,0))
        self.assertEqual(wire[14:26],pack('<6H',0xabcd,0,3,0x8000,0,1))
        with self.assertRaisesRegex(ValueError,'short block payload'):
            dsp_image(image[:-1])
        with self.assertRaisesRegex(ValueError,'release write'):
            boot_memory(blocks[:-1])

    def test_usb_checks_crc(self):
        self.assertEqual(usb_image(b'\0'*4+b'\0'*3),(0,[(0,b'')]))
        with self.assertRaisesRegex(ValueError,'CRC mismatch'):
            usb_image(b'\0'*6+b'\x01')

    def test_cpu_runs_from_reset_until_unknown(self):
        # ENA G_MODE; CALL 0003; unknown; AX0=ABCD; DM:0123=AX0; RTS.
        pm={0:0x0c000c,1:0x1c003f,2:0xffffff,3:0x4abcd0,4:0x901230,5:0x0a000f}
        dm={}
        e=io.StringIO()
        with contextlib.redirect_stdout(e):
            self.assertEqual(execute(pm,dm),(2,0xffffff))
        self.assertEqual(dm,{0x123:0xabcd})
        self.assertIn('005 P:0002 ffffff STOP',e.getvalue())

    @unittest.skipUnless(os.environ.get('EAGLE_FIXTURES'),'no local firmware fixtures')
    def test_reference_archives(self):
        p=Path(os.environ['EAGLE_FIXTURES'])
        for fw, usb, crc, stop, steps, value, size, digest in (
            ('DSPep.bin','eagleI.fw',0x26b0475f,0x0156,77,0x9afb,35361,
             'f79e94fdf79a2e62aa7dcf5dea0ceaca533a62c40785f7f2374f84940ebad2ba'),
            ('DSP9p.bin','adi930.fw',0x3c5b862f,0x0125,75,0x9aff,33483,
             'e00ffa0c1279bbe09cce1594963a6237c7af64e8661b0ce6a7f246189d528cac'),
        ):
            with self.subTest(fw=fw):
                expected,_=usb_image((p/usb).read_bytes())
                self.assertEqual(expected,crc)
                _,pages=dsp_image((p/fw).read_bytes())
                pm,dm,wire=boot_memory(pages[0])
                self.assertEqual(len(wire),size)
                self.assertEqual(sha256(wire).hexdigest(),digest)
                output=io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(execute(pm,dm),(stop,0x93fe6a))
                self.assertIn(f'{steps:03d} P:{stop:04x} 93fe6a STOP unmodeled internal-register write DM:3fe6={value:04x}',output.getvalue())


if __name__=='__main__':
    unittest.main()
