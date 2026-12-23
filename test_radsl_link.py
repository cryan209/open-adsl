import contextlib
import io
from pathlib import Path
import tempfile
import unittest

import copper
from tools import radsl_link as link


class FileLink(unittest.TestCase):
    def test_reuse(self):
        events = []
        modem = link.Link(copper.Network([copper.Cable(3000)]), log=events.append)
        down = bytes(range(256))*18
        first = modem.transfer(down, b'\x00\xff\x00')
        self.assertEqual((first.down, first.up), (down, b'\x00\xff\x00'))
        self.assertEqual((first.baud, first.retries), (680000, 0))
        second = modem.transfer(b'', b'')
        self.assertEqual((second.down, second.up), (b'', b''))
        self.assertLess(second.seconds, first.seconds)
        self.assertEqual(sum(e.startswith('POLL') for e in events), 1)
        self.assertAlmostEqual(first.seconds+second.seconds, modem.line.at/link.FS)

    def test_bidirectional_files_and_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            down, up, got_down, got_up = [Path(tmp)/name for name in ('d', 'u', 'recv-d', 'recv-u')]
            down.write_bytes(bytes(range(256))*30)
            up.write_bytes(bytes(reversed(range(256)))*6)
            log = io.StringIO()
            with contextlib.redirect_stdout(log):
                link.main(['--loop', '3800', '--input', str(down), '--upload', str(up),
                           '--output', str(got_down), '--received-up', str(got_up)])
            self.assertIn('RETRY', log.getvalue())
            self.assertIn('340/85 kbaud', log.getvalue())
            self.assertEqual(got_down.read_bytes(), down.read_bytes())
            self.assertEqual(got_up.read_bytes(), up.read_bytes())

    def test_failed_link_does_not_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)/'received'
            output.write_bytes(b'unchanged')
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as failure:
                    link.main(['--loop', '5500', '--output', str(output)])
            self.assertEqual(failure.exception.code, 1)
            self.assertEqual(output.read_bytes(), b'unchanged')

    def test_output_collision(self):
        with contextlib.redirect_stderr(io.StringIO()):
            for option in ('--input', '--upload', '--received-up'):
                with self.assertRaises(SystemExit) as failure:
                    link.main([option, 'same', '--output', './same'])
                self.assertEqual(failure.exception.code, 2)


if __name__ == '__main__':
    unittest.main()
