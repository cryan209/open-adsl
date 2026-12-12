"""Receiver-only replay with no simulated channel object in the decoder."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import aal5
import annex_c_bench
import atm
import bitloading as bl
import dmt
import gdmt_data as data
import gdmt_init as init
import pcm_replay as pcm
import psd


class ReplayTests(unittest.TestCase):
    def test_annex_a_and_b_upstream(self):
        packet = bytes(range(256))
        for annex, first, size in (("A", 7, 31), ("B", 33, 63)):
            with self.subTest(annex=annex), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                entries = [bl.Entry()] * size
                entries[first-1:first+10] = [bl.Entry(8, 512)] * 11
                table = tuple(entries)
                manifest = dict(annex=annex, side="R", sample_rate=2208000, framing=3,
                                trellis=False, bits_gains=bl.encode("c", table, annex=annex).hex(),
                                vci=35, payload_bytes=10, parity=0, span=1, depth=1)
                (root/"link.json").write_text(json.dumps(manifest))
                source = atm.CellSource(lead_in=8)
                for header, payload in aal5.segment(packet, 35):
                    source.submit(header, payload)
                tx = data.Framer(data.framing(3, [0], [10], 0, 0, 0, 1))
                def render(points):
                    return dmt.with_prefix(dmt.synthesize(points, -.011))
                with (root/"medley.f32le").open("wb") as stream:
                    for i in range(10):
                        points = init.medley_bins("up", i, annex=annex)
                        stream.write(pcm.BLOCK.pack(*render(points)))
                with (root/"showtime.f32le").open("wb") as stream:
                    for i in range(138):
                        if i % 69 == 68:
                            points = psd.sync_bins("R", table, 1., annex)
                        else:
                            points = data.map_frame(tx.push(interleaved=source.take(10)), table)
                        stream.write(pcm.BLOCK.pack(*render(points)))
                report = pcm.replay(root)
                self.assertEqual(report["packets_sha256"], [hashlib.sha256(packet).hexdigest()])
                self.assertEqual(report["crc_errors"], 0)
                with (root/"showtime.f32le").open("r+b") as stream:
                    stream.seek(68 * pcm.BLOCK.size)
                    stream.write(bytes(pcm.BLOCK.size))
                with self.assertRaisesRegex(ValueError, "sync correlation failed"):
                    pcm.replay(root)
                with (root/"showtime.f32le").open("ab") as stream:
                    stream.write(b"x")
                with self.assertRaisesRegex(ValueError, "whole SHOWTIME"):
                    pcm.replay(root)

    def test_annex_c_record_and_replay(self):
        packets = (b"downstream", b"upstream")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "recording"
            annex_c_bench.run((packets[0],), (packets[1],), capture=root, ack1=True)
            for side, packet in zip("CR", packets):
                report = pcm.replay(root/"attempt-1"/side)
                self.assertEqual(report["packets_sha256"], [hashlib.sha256(packet).hexdigest()])
                self.assertFalse(report["partial"])
                self.assertEqual(report["crc_errors"], 0)
