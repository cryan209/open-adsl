from importlib.util import find_spec
from math import cos, pi, tau
import os
from pathlib import Path
from random import Random
import unittest

from gdmt_training import N, PILOT_BIN, c_pilot

ROM_DIR = os.environ.get("NOKIA_ROM_DIR")


@unittest.skipUnless(ROM_DIR and find_spec("unicorn"), "requires archived fixtures and Unicorn")
class NokiaTrainingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tools.nokia.ghs import late_slot1

        cls.image = late_slot1((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes())

    def pilot(self):
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training import NativePilot

        return NativePilot(NativeHandshake(self.image))

    def test_logger_reads_signed_xy_power_and_status_from_sachem_aperture(self):
        from struct import pack, unpack

        pilot = self.pilot()
        power = 0x1A23456
        pilot._load_logger(complex(-0x34567, 0x12345), power)
        decoded = unpack("<fffH", pilot.native.cpu.mem_read(pilot.detector + 8, 14))
        expected_power, = unpack("<f", pack("<f", power))
        self.assertEqual(decoded, (-0x34567, 0x12345, expected_power, 0))
        self.assertEqual(pilot.arm_writes, (0x1AB5,))
        self.assertEqual(pilot.logger_reads,
                         [0x2200, 0x2202, 0x2200, 0x2204, 0x2206, 0x2900, 0x2902, 0x2902])

    def test_silent_wrong_bin_and_noncoherent_windows_do_not_advance(self):
        from tools.nokia.training import WINDOW

        pilot = self.pilot()
        noise = Random(171)
        for tone in ((0.,) * N, c_pilot(pilot=PILOT_BIN - 1),
                     c_pilot(pilot=PILOT_BIN + 1), c_pilot()):
            for i in range(2 * WINDOW):
                polarity = -1 if i & 1 else 1
                samples = [polarity * x + noise.gauss(0, 0.002) for x in tone]
                self.assertFalse(pilot.push(samples))
        self.assertEqual(pilot.monitor_writes, [])
        self.assertEqual(pilot.requests, [])

    def test_correct_pilot_advances_original_firmware(self):
        from tools.nokia.training import WINDOW

        pilot = self.pilot()
        noise = Random(172)
        for i in range(WINDOW):
            samples = [0.1 * cos(tau * PILOT_BIN * n / N + pi / 7) +
                       noise.gauss(0, 0.002) for n in range(N)]
            self.assertEqual(pilot.push(samples), i == WINDOW - 1)
        self.assertEqual(pilot.carrier, PILOT_BIN)
        self.assertEqual(pilot.detected_at, WINDOW * N)
        self.assertEqual(pilot.monitor_writes, [0x1A35])
        self.assertIn(("subscribe training monitor", (0x128, 6)), pilot.requests)
        self.assertIn("C_PILOT detected", pilot.native.log)

    def test_native_follow_up_scales_pilot_and_arms_timer(self):
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training import WINDOW
        from tools.nokia.training_monitor import FEQ_ROW, NativePilotMonitor

        results = []
        for level in (0.20, 0.10):
            pilot = NativePilotMonitor(NativeHandshake(self.image))
            block = tuple(x * level / 0.25 for x in c_pilot())
            wrong = c_pilot(pilot=PILOT_BIN - 1)
            for _ in range(WINDOW):
                self.assertFalse(pilot.push(wrong))
            self.assertIsNone(pilot.timer_request)
            self.assertEqual(pilot.feq_transfers, [])
            for _ in range(WINDOW + 32):
                if pilot.push(block):
                    break
            else:
                self.fail("native monitor never completed")
            self.assertEqual(pilot.window_size, 16)
            self.assertEqual(pilot.timer_request, (0x31335, 150))
            self.assertEqual(pilot.feq_transfers,
                             [("read", 0xC000 | FEQ_ROW, pilot.initial_words),
                              ("write", 0x8000 | FEQ_ROW, bytes(pilot.feq_words))])
            self.assertNotEqual(pilot.feq_words, pilot.initial_words)
            results.append(pilot)
        self.assertAlmostEqual(results[1].feq_gain / results[0].feq_gain, 2.0, places=3)
        self.assertNotEqual(results[0].feq_words, results[1].feq_words)

    def test_native_reverb_tone_map_matches_reference(self):
        from gdmt_training import r_reverb, r_reverb_bins
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training_reverb import build_reverb

        reverb = build_reverb(NativeHandshake(self.image))
        self.assertEqual(len(reverb.schedule), 251)
        self.assertEqual(len(reverb.bins), 25)
        self.assertEqual(reverb.bins, r_reverb_bins("A"))
        self.assertEqual(reverb.samples, r_reverb("A"))

    def test_c_messages1_native_crc_and_backup_votes(self):
        from gdmt_init import Profile
        from gdmt_messages import C_MSG1, bits_to_bytes, encode_c_rates, prefixed, with_crc
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training_messages import NativeMessages1

        decoder = NativeMessages1(NativeHandshake(self.image))
        p = Profile()
        bits = prefixed(encode_c_rates(p.c_rates1)) + with_crc(C_MSG1.encode(
            margin=p.down_margin, framing=p.c_framing, trellis=1, psd=6, max_bits=12,
        ))
        words = [0x3D90 ^ (0xFFFF * b) for b in bits]
        result = decoder.decode(words)
        self.assertTrue(result.accepted)
        self.assertFalse(result.backup)
        self.assertEqual(result.payload, bits_to_bytes(bits))
        self.assertEqual(result.parameters.offers, encode_c_rates(p.c_rates1))
        self.assertEqual((result.parameters.max_bits, result.parameters.psd_dbm_hz,
                          result.parameters.target_margin, result.parameters.framing),
                         (12, -42, p.down_margin, p.c_framing))
        # First block and second block have independent native CRC gates.
        for i in (38, 1012):
            repaired_by_backup = words.copy()
            repaired_by_backup[i] ^= 0xFF
            check = decoder.decode(repaired_by_backup)
            self.assertTrue(check.accepted)
            self.assertTrue(check.backup)
            self.assertEqual(check.payload, result.payload)
            repaired_by_backup[i] ^= 0xFF00
            self.assertFalse(decoder.decode(repaired_by_backup).accepted)

    def test_hybrid_bench_reaches_showtime_and_exchanges_data(self):
        from gdmt_init import Profile
        from tools.nokia.training import run

        down, up = bytes(range(256)), bytes(range(255, -1, -1))
        result, pilot = run(self.image, monitor=True, native_reverb=True, native_messages=True,
                            profile=Profile(aal5_down=(down,), aal5_up=(up,)))
        self.assertTrue(result.link_up, result.trace[-20:])
        self.assertEqual((result.rates["down_kbps"], result.rates["up_kbps"]), (7616, 544))
        self.assertEqual(pilot.monitor_writes, [0x1A35])
        self.assertTrue(any("detected C-REVERB1" in event for _, event in result.trace))
        self.assertTrue(any("detected R-REVERB1" in event for _, event in result.trace))
        self.assertEqual(pilot.timer_request, (0x31335, 150))
        self.assertEqual([check.accepted for check in pilot.messages.checks], [True])
        self.assertEqual(pilot.messages.checks[0].payload[:4], b"\x55" * 4)
        self.assertEqual(result.downstream["aal5_packets"], (down,))
        self.assertEqual(result.upstream["aal5_packets"], (up,))

    def test_corrupted_peer_rates_prevent_showtime_through_native_gate(self):
        from gdmt_init import Profile
        from tools.nokia.training import run

        result, pilot = run(self.image, monitor=True, native_reverb=True, native_messages=True,
                            profile=Profile(faults=frozenset({"C-RATES1"})))
        self.assertFalse(result.showtime)
        self.assertEqual(result.remote_reason, "Nokia firmware rejected C-RATES1/C-MSG1 CRC")
        self.assertEqual([(c.accepted, c.parameters) for c in pilot.messages.checks],
                         [(False, None)])

    def test_native_medley_logger_calculates_mean_and_residual_power(self):
        from gdmt_init import MedleyMeter
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training import ADC_SCALE
        from tools.nokia.training_medley import NativeMedley
        from tools.nokia.training_messages import NativeMessages1

        window = MedleyMeter("down", (63, 65), annex="A")
        window.count = 128
        # Two tones with equal amplitude and 4x different residual power.
        for tone, variance in ((63, 1000), (65, 4000)):
            window.sum[tone] = 100 * window.count / ADC_SCALE
            window.square[tone] = (100**2 + variance) * window.count / ADC_SCALE**2
        medley = NativeMedley(NativeMessages1(NativeHandshake(self.image)))
        snr, power = medley.measure(window)
        self.assertEqual(medley.means, {63: complex(100/ADC_SCALE), 65: complex(100/ADC_SCALE)})
        self.assertEqual(power, 2 * (100/ADC_SCALE)**2)
        self.assertAlmostEqual(snr[63], 9.965, places=2)
        self.assertAlmostEqual(snr[65], 3.971, places=2)

    def test_nokia_chooses_lower_rate_on_attenuated_downstream_and_still_links(self):
        from gdmt_init import Profile
        from tools.nokia.training import run

        down, up = bytes(range(256)), bytes(reversed(range(256)))
        profile = Profile(fixed_rates=True, aal5_down=(down,), aal5_up=(up,))
        observations = []
        for gain, variance in ((0.8, 0), (0.16, 0), (0.8, 1e-5), (0.8, 1e-4)):
            line_noise = {"down": {k: variance for k in range(33, 256) if k != PILOT_BIN}}
            result, pilot = run(self.image, monitor=True, native_reverb=True, native_medley=True,
                                reverse_gain=gain, line_noise=line_noise, profile=profile)
            if variance == 1e-4:
                self.assertFalse(result.showtime)
                self.assertEqual([s.option for s in pilot.medley.selections], [None, None])
                continue
            self.assertTrue(result.link_up, result.trace[-20:])
            self.assertEqual(result.downstream["aal5_packets"], (down,))
            self.assertEqual(result.upstream["aal5_packets"], (up,))
            self.assertEqual(len(pilot.medley.adaptive_payload), 130)
            self.assertEqual(pilot.medley.symbols, 512)
            first, adaptive = pilot.medley.selections
            self.assertEqual(first.option, adaptive.option)
            self.assertEqual(result.rates["down_option"], adaptive.option)
            observations.append((result.rates["down_kbps"], result.rates["up_kbps"],
                                 adaptive.option, adaptive.capacity))
        self.assertEqual([o[:3] for o in observations], [(6144, 256, 1), (4096, 256, 2), (2048, 256, 3)])
        self.assertGreater(observations[0][3], observations[1][3])

    def test_native_rejection_of_corrupt_adaptive_rate_message_blocks_showtime(self):
        from gdmt_init import Profile
        from tools.nokia.training import run

        result, pilot = run(self.image, native_medley=True,
                            profile=Profile(faults=frozenset({"C-RATES-RA"})))
        self.assertFalse(result.showtime)
        self.assertEqual(result.remote_reason, "Nokia firmware rejected C-RATES-RA/C-MSG-RA CRC")
        self.assertIsNone(pilot.medley.adaptive_payload)
        self.assertEqual([s.exchange for s in pilot.medley.selections], ["first"])

    def test_bigi_native_tone_costs_and_capacity_follow_the_line(self):
        from gdmt_init import Profile
        from gdmt_messages import C_MSG1, encode_c_rates, prefixed, with_crc
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training_bigi import BigiProbe
        from tools.nokia.training_messages import NativeMessages1

        parser = NativeMessages1(NativeHandshake(self.image))
        offer = prefixed(encode_c_rates(Profile().c_rates1))
        msg = with_crc(C_MSG1.encode(margin=6, framing=3, trellis=1, psd=7, max_bits=15))
        self.assertTrue(parser.decode([0x3D90 ^ (bit * 0xFFFF) for bit in offer + msg]).accepted)
        budgets = []
        for level in (5, 20, 34, 50):
            snr = {k: level + (k % 29 - 14) / 5 for k in range(54, 256)}
            result = BigiProbe(parser).probe(snr)
            self.assertFalse(result.exhausted)
            self.assertEqual((result.first_tone, result.last_tone, result.pilot), (38, 255, 64))
            self.assertEqual(result.snr_q4[26], 0)
            self.assertEqual(result.budget_bits[26], 0)
            self.assertAlmostEqual(result.snr_q4[27] / 16, snr[65], delta=0.07)
            self.assertTrue(all(b == 0 or 2 <= b <= 14 for b in result.budget_bits))
            self.assertEqual(sum(result.budget_bits), result.supported_bits)
            budgets.append(result.supported_bits)
        self.assertEqual(budgets, [0, 458, 1398, 2492])

    def test_native_bigi_budget_drives_simulated_showtime(self):
        from gdmt_init import Profile
        from tools.nokia.training import run

        down, up = bytes(range(256)), bytes(reversed(range(256)))
        result, pilot = run(self.image, monitor=True, native_reverb=True, native_bigi=True,
                            profile=Profile(aal5_down=(down,), aal5_up=(up,)))
        self.assertTrue(result.link_up, result.trace[-20:])
        self.assertEqual((result.rates["down_kbps"], result.rates["up_kbps"]), (7616, 544))
        self.assertEqual(result.downstream["aal5_packets"], (down,))
        self.assertEqual(result.upstream["aal5_packets"], (up,))
        capacity = pilot.bigi.results[6]
        self.assertEqual(capacity.supported_bits, 2774)
        self.assertEqual(result.rates["down_bmax"], capacity.supported_bits)
        self.assertEqual(pilot.medley.selections[-1].capacity, 2661)

    def test_native_bigi_bits_and_gains_used_by_both_peers(self):
        from bitloading import UNITY
        from gdmt_init import Profile, table_data_bits
        from tools.nokia.training import run

        down, up = bytes(range(256)), bytes(reversed(range(256)))
        profile = Profile(fixed_rates=True, aal5_down=(down,), aal5_up=(up,))
        result, pilot = run(self.image, monitor=True, native_reverb=True, native_bits_gains=True,
                            reverse_gain=0.16, profile=profile)
        self.assertTrue(result.link_up, result.trace[-20:])
        self.assertEqual((result.rates["down_kbps"], result.rates["up_kbps"]), (4096, 256))
        co_table, cpe_table = result.down_table
        self.assertEqual(co_table, cpe_table)
        self.assertEqual(table_data_bits(cpe_table, result.rates["trellis"]),
                         pilot.medley.selections[-1].required_bits)
        loaded = [e.gain for e in cpe_table if e.bits]
        self.assertTrue(any(gain != UNITY for gain in loaded))
        self.assertEqual(cpe_table[PILOT_BIN - 1].gain, round((sum(g*g for g in loaded) / len(loaded))**0.5))
        self.assertEqual(result.downstream["aal5_packets"], (down,))
        self.assertEqual(result.upstream["aal5_packets"], (up,))

    def test_final_firmware_checks_each_crc_and_uses_backup_bank(self):
        from bitloading import Entry, encode
        from gdmt_messages import (C_MSG2, MessageError, bits_of, bits_to_bytes,
                                   bytes_to_bits, select_pattern, with_crc)
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training_final import NativeFinalMessages
        from tools.nokia.training_medley import NativeMedley
        from tools.nokia.training_messages import NativeMessages1

        parser = NativeFinalMessages(NativeMessages1(NativeHandshake(self.image)))
        table = tuple(Entry(2, g) for g in (0,)*6 + (256, 512, 1024) + (512,)*22)
        table = tuple(e if e.gain else Entry() for e in table)
        header = C_MSG2.encode(attenuation=5, margin=6, bmax=130)
        bits = (with_crc(header) + with_crc(bits_of(select_pattern(1, 1), 8))
                + with_crc(bytes_to_bits(encode("c", table))))
        payload = bits_to_bytes(bits)
        pair = NativeMedley._pair_swap
        full = [pair(b) * 0x101 for b in payload]
        msg, tone_table = parser.decode(full, 1)
        self.assertEqual(msg, dict(option=(1, 1), attenuation=5, margin=6, bmax=130))
        self.assertEqual(tone_table, table)
        self.assertEqual(parser.checks[-1].native_tones, (7, 29))
        for index, block in ((0, "C-MSG2"), (6, "C-RATES2"), (15, "C-B&G")):
            corrupt = full.copy()
            corrupt[index] ^= 1
            self.assertEqual(parser.decode(corrupt, 1), (msg, table))
            self.assertEqual(parser.checks[-1].backup_blocks, (block,))
            corrupt[index] ^= 0x100
            with self.assertRaisesRegex(MessageError, "CRC error"):
                parser.decode(corrupt, 1)
        with self.assertRaisesRegex(MessageError, "Nokia rejected"):
            parser.decode(full, 2)

    def test_native_final_receive_blocks_bad_waveforms_and_exchanges_exact_packets(self):
        from gdmt_init import Profile
        from tools.nokia.training import run

        down, up = bytes(range(256)), bytes(reversed(range(256)))
        for failure in (None, "C-MSG2", "C-RATES2", "C-B&G"):
            profile = Profile(fixed_rates=True, aal5_down=(down,), aal5_up=(up,),
                              faults=frozenset({failure}) if failure else frozenset())
            result, pilot = run(self.image, monitor=True, native_reverb=True, native_final=True,
                                profile=profile)
            seen = pilot.final_messages.checks[-1]
            if failure:
                self.assertFalse(result.showtime)
                self.assertEqual(seen.outcome, ("CRC error for C_BIGI" if failure == "C-B&G"
                                                else "CRC error for C_MESSAGES2"))
                self.assertIsNone(seen.payload)
            else:
                self.assertTrue(result.link_up, result.trace[-20:])
                self.assertEqual(seen.outcome, "accepted")
                self.assertEqual(seen.native_tones, (7, 29))
                self.assertEqual(result.downstream["aal5_packets"], (down,))
                self.assertEqual(result.upstream["aal5_packets"], (up,))
                self.assertEqual(result.up_table[0], result.up_table[1])
                reply = pilot.bigi.probes[6].reply
                self.assertIsNotNone(reply)
                self.assertEqual(len(reply.wire), 512)
                self.assertTrue(reply.data_tones_match)
                self.assertEqual(reply.pilot_gain, 483)
                self.assertGreater(reply.rms_gain, reply.pilot_gain)

    def test_unmodified_firmware_reply_over_pcm(self):
        from bitloading import encode
        from gdmt_init import Profile
        from tools.nokia.training import run

        down, up = bytes(range(256)), bytes(reversed(range(256)))
        for allow, fault in ((False, None), (True, "R-B&G"), (True, "R-RATES2"),
                             (True, "R-RATES1"), (True, "R-MSG1"),
                             (True, "R-MSG-RA"), (True, "R-RATES-RA"), (True, None)):
            profile = Profile(fixed_rates=True, aal5_down=(down,), aal5_up=(up,),
                              faults=frozenset({fault}) if fault else frozenset())
            result, pilot = run(self.image, monitor=True, native_reverb=True,
                                native_rbg=True, allow_nokia_pilot=allow, native_rate2=True,
                                native_rate_ra=True, native_rate1=True, profile=profile)
            first_wire, first_header = pilot.rate1_replies[0]
            self.assertEqual(len(first_wire), 58)
            self.assertEqual(first_wire[:4], b"UUUU")
            self.assertEqual((first_header["framing"], first_header["max_bits"]), (3, 14))
            self.assertEqual((first_header["half_s"], first_header["ntr"]), (1, 0))
            if fault in ("R-RATES1", "R-MSG1"):
                self.assertFalse(result.showtime)
                self.assertIn("R-CRC1" if fault == "R-RATES1" else "R-CRC2", result.central_reason)
                self.assertEqual(pilot.rate2_replies, [])
                continue
            ra_wire, ra_header = pilot.rate_ra_replies[0]
            self.assertEqual(len(ra_wire), 15)
            self.assertEqual(ra_header["bmax"], 2774)
            self.assertEqual(ra_header["loaded"], 217)
            self.assertEqual(ra_header["coding_gain"], 6)
            if fault in ("R-MSG-RA", "R-RATES-RA"):
                self.assertFalse(result.showtime)
                self.assertIn("R-CRC-RA1" if fault == "R-MSG-RA" else "R-CRC-RA2",
                              result.central_reason)
                self.assertEqual(pilot.rate2_replies, [])
                continue
            wire, header = pilot.rate2_replies[0]
            self.assertEqual(len(wire), 9)
            self.assertEqual(header["bmax"], 2774)
            if fault == "R-RATES2":
                self.assertFalse(result.showtime)
                self.assertIn("R-CRC4", result.central_reason)
                continue
            reply = pilot.bigi.probes[6].reply
            self.assertEqual((reply.pilot_gain, reply.rms_gain), (483, 529))
            if not allow:
                self.assertFalse(result.showtime)
                self.assertEqual(result.central_reason, "R-B&G pilot entry must be b=0, g=gsync")
            elif fault:
                self.assertFalse(result.showtime)
                self.assertIn("R-CRC5", result.central_reason)
            else:
                self.assertTrue(result.link_up, result.trace[-20:])
                self.assertEqual((result.rates["down_kbps"], result.rates["up_kbps"]), (6144, 256))
                self.assertEqual(result.down_table, (reply.table, reply.table))
                self.assertEqual(encode("r", result.down_table[0]), reply.wire[:-2])
                self.assertEqual(result.downstream["aal5_packets"], (down,))
                self.assertEqual(result.upstream["aal5_packets"], (up,))

    def test_cleaner_line_negotiates_more_than_544_kbps_upstream(self):
        from random import Random

        from gdmt_init import Profile
        from tools.nokia.training import run

        rng = Random(913)
        down, up = (bytes(rng.randrange(256) for _ in range(8192)) for _ in range(2))
        profile = Profile(showtime_superframes=48, aal5_down=(down,), aal5_up=(up,))
        result, pilot = run(self.image, monitor=True, native_reverb=True, native_rate1=True,
                            native_rate_ra=True, native_rate2=True, native_rbg=True,
                            allow_nokia_pilot=True, shared_capabilities=True, native_rate1_timer=True,
                            native_measurement_irq=True, noise=0.0002, profile=profile)
        self.assertTrue(result.link_up, result.trace[-20:])
        self.assertEqual((result.rates["down_kbps"], result.rates["up_kbps"]), (7616, 1024))
        self.assertEqual(pilot.rate1_replies[0][1]["max_bits"], 14)
        self.assertTrue(pilot.messages.shared_capabilities)
        expiry = pilot.messages.rate1_expiry
        self.assertEqual((expiry.symbol, expiry.posted_events, expiry.counter_command),
                         (474, 1, 0x8000))
        probe = pilot.bigi.probes[6]
        self.assertEqual(probe.caps, pilot.messages.caps)
        self.assertEqual(probe.supported, 3012)
        self.assertEqual(probe.measurement_events, 1)
        arm = probe.acquisition
        self.assertEqual((arm.delay_ticks, arm.initial_control, arm.armed_control, arm.next_pc),
                         (280, 0xA045, 0xA07B, 0x2B688))
        self.assertEqual(probe.reply.table[63].bits, 0)
        for direction, expected in ((result.downstream, down), (result.upstream, up)):
            self.assertEqual(direction["aal5_packets"], (expected,))
            self.assertEqual((direction["crc_errors"], direction["uncorrectable"]), (0, 0))
