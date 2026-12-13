import random
import unittest

from ghs import frame, modulate
from ghs_frames import FrameReceiver, exchange, exchange_wire


class FrameStreamTests(unittest.TestCase):
    def test_unaligned_stream_rejects_damage_and_resumes(self):
        for side in "rc":
            first = b"\x03\x01\x7e\x7d"
            second = b"\x02\x01\x00\xff"
            bad = bytearray(frame(first))
            bad[4] ^= 0x02
            rng = random.Random(31)
            wave = [0.0] * 387 + modulate(side, bytes(bad) + frame(second) * 2)
            wave.extend([0.0] * (-len(wave) % 256))
            wave = [-0.32 * v + rng.gauss(0, 0.07) for v in wave]
            self.assertEqual(list(FrameReceiver(side).decode(wave)), [second, second])

    def test_checked_request_drives_one_response(self):
        request = b"\x03\x01\x7d"
        response = b"\x02\x01\x7e"
        seen = []

        def reply(segment):
            seen.append(segment)
            return frame(response)

        damaged = bytearray(frame(request))
        damaged[3] ^= 1
        remote, central, _ = exchange_wire(bytes(damaged) + frame(request), reply)
        self.assertEqual(seen, [request])
        self.assertEqual((remote, central), (response, request))

    def test_wire_callbacks_preserve_escapes_and_final_ack(self):
        # Escape an ordinary octet so re-framing would change the wire.
        request = frame(b"\x03\x01")
        escaped = request[:3] + b"\x7d\x23" + request[4:]
        response = frame(b"\x02\x01")
        seen = []

        def reply(wire):
            seen.append(wire)
            return response

        def followup(wire):
            seen.append(wire)
            return frame(b"\x10\x03")

        cl, clr, ack, _ = exchange_wire(escaped, reply, followup=followup,
                                         wire_callbacks=True)
        self.assertEqual(seen, [escaped, response])
        self.assertEqual((cl, clr, ack), (b"\x02\x01", b"\x03\x01", b"\x10\x03"))

    def test_duplex_after_startup_same_pcm_stream(self):
        remote, central, ms = exchange(b"\x03\x01\x7e\x7d", b"\x02\x01\x55\xaa",
                                       delay=8534, noise=0.075)
        self.assertEqual(remote.hex(), "020155aa")
        self.assertEqual(central.hex(), "03017e7d")
        self.assertLess(ms, 1200)
