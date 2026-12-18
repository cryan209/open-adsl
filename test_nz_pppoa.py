"""Historical NZ VC-MUX service: cell costs, PVC filtering and G.dmt delivery."""
import unittest
from unittest.mock import patch

import aal5
import gdmt_init
from tools import nz_adsl as nz, nz_pppoa as ppp


class PPPoATests(unittest.TestCase):
    def test_datagrams_and_cell_boundary(self):
        for size, count in ((40, 2), (1478, 31), (1479, 32), (1500, 32)):
            frame = ppp.packet(size, 3)
            self.assertEqual(frame[:3], b'\x00\x21\x45')
            self.assertEqual(len(frame), size+2)
            ip, tcp = frame[2:22], frame[22:]
            self.assertEqual(ppp.checksum(ip), 0)
            pseudo = ip[12:] + b'\0\x06' + len(tcp).to_bytes(2, 'big')
            self.assertEqual(ppp.checksum(pseudo + tcp), 0)
            self.assertEqual(ppp.cells(size), count)

    def test_euba_two_pvcs(self):
        data = ppp.packet(1492)
        frame = ppp.bridged(data)
        self.assertEqual(frame[:10], bytes.fromhex('aaaa030080c200070000'))
        self.assertEqual(frame[22:34], bytes.fromhex('8100000a88641100000105d6'))
        self.assertEqual(frame[34:], data)
        self.assertEqual(len(frame)+8, 32*48)
        with self.assertRaises(ValueError):
            ppp.bridged(ppp.packet(1493))
        config = nz.framing(7170, 'down', 512, large=True)
        self.assertEqual(ppp.replay(config, 1492, 3, dual=True),
                         {(0, 100): 3, (0, 110): 3, (8, 35): 0})

    def test_ack_limited(self):
        self.assertAlmostEqual(ppp.ceiling(24e6, 1200e3, 1500, 1), 600e3*1460/53)
        self.assertAlmostEqual(ppp.ceiling(24e6, 1200e3, 1500, 2), 750e3*1460/53)
        with self.assertRaises(ValueError):
            ppp.ceiling(24e6, 1200e3, 1500, 0)

    def test_old_delay_limit_and_pvc_filters(self):
        old = nz.framing(1120, 'down', 512, delay_ms=16)
        new = nz.framing(1120, 'down', 512, delay_ms=8)
        self.assertGreater(old.paths[0].net_rate(), new.paths[0].net_rate())
        for config, delay in [(old, 16), (new, 8)]:
            config.validate('down', 512)
            self.assertEqual(config.paths[0].delay_ms, delay)
            self.assertGreaterEqual(nz.inp(config.paths[0]), 2)
            self.assertEqual(ppp.replay(config, count=3), {(0, 100): 3, (8, 35): 0})
        self.assertEqual(nz.framing(7170, 'down', 512, delay_ms=16), nz.framing(7170, 'down', 512))
        with self.assertRaises(ValueError):
            nz.framing(1120, 'down', 512, delay_ms=0)

    def test_gdmt_jetstream_vci(self):
        down = (ppp.packet(1500), ppp.packet(1479, 1))
        up = (ppp.packet(40, reverse=True),)
        profile = gdmt_init.Profile(aal5_down=down, aal5_up=up, aal5_vci=100, n_up_max=13)
        with patch('gdmt_init.aal5.segment', wraps=aal5.segment) as segment:
            result = gdmt_init.initialize(profile=profile, noise=0.005)
        self.assertTrue(result.link_up)
        self.assertEqual(result.downstream['aal5_packets'], down)
        self.assertEqual(result.upstream['aal5_packets'], up)
        self.assertEqual({call.args[1] for call in segment.call_args_list}, {100})
        for vci in (0, 31, 65536):
            with self.assertRaisesRegex(ValueError, 'VCI'):
                gdmt_init.initialize(profile=gdmt_init.Profile(aal5_down=down, aal5_vci=vci))
