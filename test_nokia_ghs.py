from importlib.util import find_spec
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import ghs_negotiation as g

ROM_DIR = os.environ.get("NOKIA_ROM_DIR")
HAVE_UC = find_spec("unicorn") is not None


@unittest.skipUnless(ROM_DIR and HAVE_UC, "requires archived fixtures and Unicorn")
class NokiaNativeHandshakeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tools.nokia.ghs import late_slot1
        cls.image = late_slot1((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes())

    def test_transaction_with_bench_atu_c(self):
        from tools.nokia.ghs import transaction
        trace, bench, _ = transaction(self.image)
        self.assertEqual([(s, o.hex()) for s, o in trace], [
            ("nokia", "0301000000000000000080808489d2ca"),
            ("bench", "0201000000000000000080808481d3"),
            ("nokia", "1001"),
            ("nokia", "000180808081d2"),
            ("bench", "1001"),
        ])
        self.assertEqual(bench.state, "wait_cleardown")
        self.assertEqual(bench.selection, g.AnnexA.R_ACK2 | g.AnnexA.ATM)

    def test_d50_observes_native_handshake_pcm(self):
        from ghs_pcm import BLOCK, FLIP
        from tools.nokia.ghs import pcm_transaction
        from tools.nokia_d50.m1122 import Monitor

        monitor = Monitor()
        remote, central = pcm_transaction(
            self.image, gain=-0.7, noise=0.002, reverse_gain=0.8, reverse_delay=511,
            upstream_observer=monitor)
        self.assertEqual(central.mode, "G.dmt Annex A")
        self.assertEqual(monitor.blocks * BLOCK, remote.epoch_samples)
        self.assertFalse(monitor.hits[8])
        self.assertEqual([monitor.hits[k][0] for k in (9, 17, 25)], [10]*3)
        first, second, third = monitor.reversals
        self.assertEqual((second-first, third-second), (FLIP, FLIP))
        self.assertLess(monitor.request, monitor.silence)
        self.assertLess(monitor.silence, monitor.reacquired)
        self.assertLess(monitor.reacquired * BLOCK, 217 * 1104)

    def test_d50_drives_c_tones_without_stock_request(self):
        from ghs_pcm import BLOCK, FS, Receiver, Signal
        from tools.nokia.ghs import pcm_transaction
        from tools.nokia_d50.m1122 import Monitor

        receive = Receiver.receive

        def suppress_request(rx, samples):
            signal = receive(rx, samples)
            return None if signal == Signal.R_REQUEST else signal

        monitor = Monitor()
        with patch.object(Receiver, "receive", suppress_request):
            remote, central = pcm_transaction(
                self.image, gain=-0.7, noise=0.002, reverse_gain=0.8, reverse_delay=511,
                central_request_detector=monitor.detect_request)
        start_ms = (monitor.request - 1) * BLOCK * 1000 // FS
        self.assertEqual([t for t, tx, _ in central.startup.trace if tx == "C-TONES"], [start_ms])
        self.assertLess(monitor.request, monitor.silence)
        self.assertLess(monitor.silence, monitor.reacquired)
        self.assertTrue(remote.done and central.done)
        self.assertEqual(remote.negotiation.selection, g.AnnexA.R_ACK2 | g.AnnexA.ATM)
        self.assertEqual(remote.negotiation.selection, central.negotiation.selection)

    def test_no_c_tones_when_d50_input_is_silent(self):
        from ghs_pcm import NegotiationTimeout
        from tools.nokia.ghs import pcm_transaction
        from tools.nokia_d50.m1122 import Monitor

        # Leave the normal receiver connected. Only the D50 ADC is muted.
        monitor = Monitor(scale=0)
        with self.assertRaisesRegex(NegotiationTimeout, "central=wait_request"):
            pcm_transaction(self.image, central_request_detector=monitor.detect_request)
        self.assertIsNone(monitor.request)
        self.assertFalse(any(monitor.hits.values()))

    def test_native_messages_over_noisy_pcm_through_cleardown(self):
        from ghs import FS
        from tools.nokia.ghs import Configuration, pcm_transaction

        remote, central = pcm_transaction(
            self.image, config=Configuration(tx_nsif=True),
            delay_samples=8534, reverse_delay=8645, gain=-0.33,
            reverse_gain=0.42, noise=0.075,
        )
        self.assertEqual(remote.mode, "G.dmt Annex A")
        self.assertEqual(remote.negotiation.selection, g.AnnexA.R_ACK2 | g.AnnexA.ATM)
        self.assertEqual(remote.negotiation.selection, central.negotiation.selection)
        self.assertEqual(remote.epoch_samples, central.epoch_samples)
        self.assertLess(remote.epoch_samples, 2 * FS)
        self.assertEqual([(side, msg.hex()) for side, msg in remote.negotiation.octets], [
            ("nokia", "03010000000000000000c0808489d2ca010e0f00414c434281890103c00103c0"),
            ("bench", "0201000000000000000080808481d3"),
            ("nokia", "1001"),
            ("nokia", "000180808081d2"),
            ("bench", "1001"),
        ])
        self.assertEqual([(action, event) for _, action, event in central.negotiation.trace], [
            ("rx", "CLR"), ("queue", "CL"), ("rx", "ACK(1)"), ("rx", "MS"),
            ("queue", "ACK(1)"), ("rx", "R-GALF2"), ("local", "cleardown complete"),
        ])
        self.assertTrue(remote.tx.silent and central.tx.silent)

    def test_native_frame_codec_escapes_payload_and_fcs(self):
        from ghs import frame, unframe
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.ghs_framing import NativeFraming

        native = NativeFraming(NativeHandshake(self.image))
        for payload in (b"\x1b\x00", b"\x7d\x7e", b"abc", b"\x7d\x7e" * 32):
            with self.subTest(payload=payload):
                expected = frame(payload)
                wire = native.encode(payload)
                # Native 16-bit FIFO pads an odd final word with a flag.
                self.assertIn(wire, (expected, expected + b"~"))
                self.assertEqual(unframe(wire), payload)
                self.assertEqual(native.decode(expected), payload)
                corrupted = bytearray(expected)
                corrupted[4] ^= 1
                with self.assertRaises(ValueError):
                    native.decode(bytes(corrupted))
                self.assertEqual(native.decode(wire), payload)
        self.assertEqual(native.encode(b"\x1b\x00").hex(), "7e7e7e1b007d5e7d5e7e7e")
        # A trailing escape must fail even after a perfectly good FCS.
        with self.assertRaises(ValueError):
            native.decode(frame(b"abc")[:-2] + b"}~~")

    def test_native_phase_words_match_reference_modulator(self):
        from ghs import Signal
        from ghs_pcm import BPS, Transmitter
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.ghs_framing import NativeFraming

        native = NativeFraming(NativeHandshake(self.image))
        a, b = Transmitter("r", phase_octet=native.phase_octet), Transmitter("r")
        # Both initial polarities and all bit patterns, including flags/escapes.
        for start in (1, -1):
            for sender in (a, b):
                sender.signal, sender.phase = None, start
                sender.pending.extend(bytes(range(256)))
            for _ in range(BPS * 8 * 257):
                self.assertEqual(a.emit(Signal.R_FLAG), b.emit(Signal.R_FLAG))

    def test_bad_native_ms_is_not_acknowledged_by_the_bench(self):
        from ghs_pcm import NegotiationTimeout
        from tools.nokia.ghs import pcm_transaction
        from tools.nokia.ghs_framing import NativeFraming

        encode = NativeFraming.encode

        def damaged_ms(codec, segment):
            wire = bytearray(encode(codec, segment))
            if segment[0] == g.Message.MS:
                wire[4] ^= 1
            return bytes(wire)

        with patch.object(NativeFraming, "encode", damaged_ms):
            with self.assertRaisesRegex(NegotiationTimeout,
                                        "remote=wait_selection_ack, central=wait_ms"):
                pcm_transaction(self.image)

    def test_nokia_rejects_noisy_wire_with_damaged_cl_crc(self):
        from ghs import frame
        from ghs_pcm import NegotiationTimeout
        from tools.nokia.ghs import pcm_transaction
        from tools.nokia.ghs_framing import NativeFraming

        rejected = []
        decode = NativeFraming.decode

        def capture_reject(codec, wire):
            try:
                return decode(codec, wire)
            except ValueError:
                rejected.append(wire)
                raise

        def damaged_cl(segment):
            wire = bytearray(frame(segment))
            if segment[0] == g.Message.CL:
                wire[4] ^= 1
            return bytes(wire)

        with patch("ghs_pcm.frame", side_effect=damaged_cl), patch.object(
                NativeFraming, "decode", capture_reject):
            with self.assertRaisesRegex(NegotiationTimeout, "remote=wait_cl, central=wait_cap_ack"):
                pcm_transaction(self.image, noise=0.025)
        self.assertIn(damaged_cl(g.encode_modes(g.Message.CL, {"A": g.DEFAULT_CAPABILITIES})),
                      rejected)

    def test_non_standard_field_sets_identification_bit(self):
        from tools.nokia.ghs import Configuration, NativeHandshake
        clr = NativeHandshake(self.image, Configuration(tx_nsif=True)).compose("CLR")
        self.assertEqual(clr.hex(), "03010000000000000000c08084" "89d2ca"
                         "010e0f00414c4342818901" "03c00103c0")
        self.assertEqual(g.decode_modes(clr), (g.Message.CLR, {"A": g.AnnexA.R_ACK2 | g.AnnexA.ATM}))

    def test_no_common_transport_gives_empty_ms(self):
        from tools.nokia.ghs import transaction
        A = g.AnnexA
        trace, bench, _ = transaction(self.image, A.R_ACK1 | A.R_ACK2 | A.STM)
        self.assertEqual(trace[3][1].hex(), "0001808080" "80")
        self.assertEqual(bench.selection, A(0))

    def test_configuration_selects_standards(self):
        from tools.nokia.ghs import Configuration, NativeHandshake
        dmt = NativeHandshake(self.image, Configuration(lite=False)).compose("CLR")
        lite = NativeHandshake(self.image, Configuration(dmt=False)).compose("CLR")
        self.assertEqual(dmt[13:].hex(), "81d2")
        self.assertEqual(lite[13:].hex(), "88ca")


if __name__ == "__main__":
    unittest.main()
