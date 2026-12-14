"""Optional native controls using the local build and verified images."""
from pathlib import Path
import unittest

from ghs import frame, unframe
import ghs_vdsl2 as hs
from tools.metanoia.vdsl2 import Central
from tools.metanoia import native

ROOT = Path(__file__).parent / 'specs/pdfs/dsl-co'
RUNNER = ROOT / 'metanoia-local/metaHandshake'
AWARD = ROOT / 'metanoia-local/award.b'
XENOS = ROOT / 'public-archives/planet-xenos-v1416c4-firmware_package.b'


@unittest.skipUnless(all(p.is_file() for p in (RUNNER, AWARD, XENOS)),
                     'local Metanoia images and metaHandshake required')
class NativeSelection(unittest.TestCase):
    def test_firmware_showtime(self):
        for image in (AWARD, XENOS):
            with self.subTest(image=image.name):
                central = Central(RUNNER, image.read_bytes())
                remote = native.Remote(RUNNER, AWARD.read_bytes())
                native.handshake(central, remote)
                histories = native.discover(central, remote, showtime=True)
                for endpoint, frames in zip((central, remote), histories):
                    self.assertEqual(frames[-1], "3333300000333330")
                    # Suppress the far-end SYNCHRO sequence. Neither DSP
                    # should advance into its data handlers.
                    with self.assertRaisesRegex(RuntimeError, "DSP exit 39"):
                        native.replay(endpoint, "--discovery=" +
                                      ",".join(frames[:-1] + ["0" * 16]) + ",")
                    pmd = bytearray.fromhex(frames[-2])
                    pmd[5] ^= 1
                    with self.assertRaisesRegex(RuntimeError, "DSP exit 21"):
                        native.replay(endpoint, "--discovery=" +
                                      ",".join(frames[:-2] + [pmd.hex(), frames[-1]]) + ",")

    def test_two_dsp_discovery(self):
        for image in (AWARD, XENOS):
            with self.subTest(image=image.name):
                central = Central(RUNNER, image.read_bytes())
                remote = native.Remote(RUNNER, AWARD.read_bytes())
                native.handshake(central, remote)
                signature, reply, request, response = native.discover(central, remote)
                # Bypass the Python monitor to exercise each guest FCS check.
                for endpoint, prefix, wire in [
                        (remote, "", signature), (central, "", reply),
                        (remote, signature.hex() + ",", request),
                        (central, reply.hex() + ",", response)]:
                    damaged = bytearray(wire)
                    damaged[5] ^= 1
                    with self.assertRaisesRegex(RuntimeError, "DSP exit 21"):
                        native.replay(endpoint, "--discovery=" + prefix + damaged.hex())

    def start(self, image, offer):
        central = Central(RUNNER, image.read_bytes())
        first = unframe(central.receive(frame(offer)))
        self.assertEqual(len(first), 64)
        second = unframe(central.receive(frame(hs.ACK2)))
        self.assertEqual(central.receive(frame(hs.ACK1)), b'')
        return central, first + second

    def test_mode_selection_and_ack_control(self):
        for image in (AWARD, XENOS):
            for profile in (0x100, 0x400):  # 17a, then unadvertised 35b
                with self.subTest(image=image.name, profile=profile):
                    central, cl = self.start(image, hs.request())
                    hs.agree(cl)
                    self.assertEqual((central.local, central.peer), (0x33f, 0x100))
                    ms = bytearray(hs.selection())
                    ms[14] = 0x40 | (profile >> 8)
                    response = unframe(central.receive(frame(ms)))
                    self.assertEqual(response, bytes.fromhex('1003'))
                    self.assertEqual(central.local, profile)
                    self.assertEqual(central.peer, 0x100)

    def test_dsp_choice_tracks_offer(self):
        for image in (AWARD, XENOS):
            for profile in (0x100, 0x10, 1):
                with self.subTest(image=image.name, profile=profile):
                    offer = bytearray(hs.request())
                    offer[21:23] = bytes([profile & 63, 0x40 | (profile >> 8)])
                    central, _ = self.start(image, offer)
                    ms = unframe(central.receive(frame(bytes.fromhex('0101'))))
                    # Diagnostic only. Retained silent-period bit prevents
                    # treating this as the demo's ordinary mode selection.
                    self.assertEqual(ms[:5], bytes.fromhex('0001c08084'))
                    self.assertEqual(ms[13:15], offer[21:23])
                    self.assertEqual((central.local, central.peer), (profile, profile))
