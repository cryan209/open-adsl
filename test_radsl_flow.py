import random
import unittest

import copper
from tools import radsl_flow as flow, radsl_link as link


class Flow(unittest.TestCase):
    def test_lost_first_chunk_limits_window(self):
        data = bytes(range(256))*180
        c, r = flow.Endpoint(b'D', data), flow.Endpoint(b'U', b'')
        for tick in range(12):
            ds = c.launch(tick, 8)
            us = r.launch(tick, 1)
            for pdu in ds:
                seq = flow.HEADER.unpack_from(pdu)[2]
                if tick == 0 and seq == 0:
                    continue
                self.assertTrue(r.accept(pdu))
            self.assertTrue(c.accept(us[0]))
            if tick == 1:
                self.assertEqual((len(r.buffer), len(r.received)), (15, 0))
                self.assertEqual(c.next_tx, flow.WINDOW)
            if tick == 2:
                self.assertEqual(len(r.received), flow.WINDOW*flow.CHUNK)
            if c.done and r.done:
                break
        self.assertTrue(c.done and r.done)
        self.assertEqual(r.received, data)
        self.assertEqual((c.repeats, r.duplicates), (1, 0))

    def test_invalid_report_cannot_retire_data(self):
        c = flow.Endpoint(b'D', b'payload')
        c.launch(0, 1)
        for pdu in (b'', flow.HEADER.pack(b'U', 0, 0, 2, 0),
                    flow.HEADER.pack(b'U', 0, 0, 0, 2), flow.HEADER.pack(b'D', 0, 0, 1, 0),
                    flow.HEADER.pack(b'U', 1, 0, 1, 0)):
            self.assertFalse(c.accept(pdu))
            self.assertFalse(c.done)
            self.assertEqual(set(c.pending), {0})
        self.assertTrue(c.exhausted(2, 1))
        c.retrained()
        self.assertFalse(c.exhausted(2, 1))
        self.assertEqual(c.launch(2, 1)[0][flow.HEADER.size:], b'payload')

    def test_ordering_and_duplicates(self):
        data = b'0123456789'*900
        c, r = flow.Endpoint(b'D', data), flow.Endpoint(b'U', b'')
        ds = c.launch(0, 8)
        for pdu in ds[::-1]+ds:
            self.assertTrue(r.accept(pdu))
        self.assertEqual(r.received, data)
        self.assertEqual(r.duplicates, c.count)
        self.assertFalse(c.done)
        self.assertTrue(c.accept(r.launch(1, 1)[0]))
        self.assertTrue(c.done)


class OnWire(unittest.TestCase):
    def test_one_damaged_downstream_packet(self):
        modem = link.Link(copper.Network([copper.Cable(3000)]))
        modem._train(680000)
        # Disturb the second downstream payload at the remote ADC.
        start = modem.line.at+modem.line.delay+link.FS*4096//modem.baud+4500
        modem.line.inject(start, 'R', [.1, -.1]*160)
        data = bytes(range(256))*30
        result = modem.transfer(data, b'abc')
        self.assertEqual((result.down, result.up), (data, b'abc'))
        self.assertEqual((result.repeats, result.duplicates, result.retries), (1, 0, 0))
        self.assertEqual(result.baud, 680000)

    def test_lost_return_ack(self):
        modem = link.Link(copper.Network([copper.Cable(3000)]))
        modem._train(680000)
        # In the second launch the upstream PDU carries only the ACK.
        start = modem.line.at+link.FS*4096//85000+2*modem.line.delay+36000
        rng = random.Random(0)
        modem.line.inject(start, 'C', [rng.uniform(-1, 1) for _ in range(3500)])
        result = modem.transfer(b'abc', b'xyz')
        self.assertEqual((result.down, result.up), (b'abc', b'xyz'))
        self.assertEqual((result.repeats, result.duplicates, result.retries), (1, 1, 0))


if __name__ == '__main__':
    unittest.main()
