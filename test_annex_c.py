"""Annex C and G.992.1 Cor.2 hyperframe and control vectors."""
import io
import random
import unittest
from unittest.mock import patch

import annex_c as ac
import annex_c_bench as bench
import bitloading as bl
import dmt
import gdmt_messages as msg
import gdmt_data as data
import maintenance
import oam
from firmware_fft import needs_exact_transform


class WindowTests(unittest.TestCase):
    def test_phase_and_schedule(self):
        for side, sync, short in (("C", [206, 275], [2, 9, 15, 16, 20, 22, 23, 27, 29, 30]),
                                  ("R", [68, 137], [2, 6, 8, 9, 13, 15, 16, 22, 23, 29])):
            self.assertEqual(sum(n for _, n in ac.TRAINING[side]), 23805)
            self.assertEqual(sum(n for _, n in ac.EXCHANGE[side]) % 345, 0)
            self.assertEqual(sum(ac.fext(side, i, False) for i in range(345)), 130)
            self.assertEqual([i for i in range(68, 345, 69) if ac.fext(side, i)], sync)
            data = [ac.fext(side, i) for i in range(345) if i % 69 != 68]
            self.assertEqual(sum(data), 126)
            self.assertEqual([i for i in range(34) if sum(data[10*i:10*i+10]) == 3], short)
            self.assertEqual(sum(ac.fext(side, n) for n in ac.interval(side, "B&G")),
                             126 if side == "C" else 1022)
        self.assertEqual(ac.capacity(111, 88), 96)
        self.assertEqual(ac.estimation_window("C", 4), None)
        self.assertEqual(ac.estimation_window("R", 4), None)

    def test_exchange_waits_for_peer_crc_and_processing(self):
        for c, r in ((0, 0), (500, 700), (1500, 1500), (331, 208)):
            schedule = ac.exchange_schedule(c, r)
            for side, peer_state, reply, offset, extra in (
                    ("R", "RATES1", "SEGUE2", 208, 7),
                    ("C", "MSG-RA", "SEGUE2", 287, 6),
                    ("R", "RATES-RA", "SEGUE-RA", 330, 7),
                    ("C", "MSG2", "SEGUE-RA", 300, 7),
                    ("R", "B&G", "SEGUE4", 319, 6),
                    ("C", "B&G", "SEGUE3", 330, 4),
                    ("R", "SEGUE3", "SEGUE5", 332, 10)):
                peer = "R" if side == "C" else "C"
                end = ac.interval(peer, peer_state, schedule).stop
                start = ac.interval(side, reply, schedule).start
                self.assertIn(start-end, [offset + 345*n for n in range(extra+1)])
                self.assertGreaterEqual(start-end, c if side == "C" else r)
            for side in "CR":
                self.assertEqual(sum(n for _, n in schedule[side]) % 345, 0)
                for name, _ in schedule[side]:
                    actual = ac.interval(side, name, schedule)
                    if not name.startswith("REVERB"):
                        self.assertEqual(actual.start % 345, ac.interval(side, name).start % 345)
        with self.assertRaisesRegex(ValueError, "R-REVERB3"):
            ac.exchange_schedule(0, 2624)
        with self.assertRaisesRegex(ValueError, "C-REVERB5"):
            ac.exchange_schedule(1800, 1800)

    def test_pilot_detects_shift_and_inversion(self):
        pilot = [ac.pilot(i) for i in range(345)]
        self.assertGreater(dmt.spectrum(pilot[0])[48].imag, 0)
        self.assertLess(dmt.spectrum(pilot[5])[48].imag, 0)
        self.assertEqual(ac.recover_phase(tuple(-x for x in s) for s in pilot[97:] + pilot[:97]), 97)
        with self.assertRaises(ValueError):
            ac.recover_phase([pilot[0]] * 345)

    def test_unknown_sample_offsets(self):
        for side in "CR":
            for delay in (0, 1, 127, 257, 511, 512, 513, 8534, 16383):
                path = bench.Path(side, -.6, .001, .005, False, 4, delay)
                if side == "C":
                    self.assertEqual(path.acquire_pilot(), 0)
                path.train()
                self.assertEqual(path.boundary, delay)

    @needs_exact_transform("a 20 dB FEXT/NEXT split above the firmware IFFT's 52 dB floor")
    def test_both_medley_prbs_conventions(self):
        for side in "CR":
            for advance in (True, False):
                path = bench.Path(side, -.5, .001, .03, False, 3)
                far, near = path.measure(advance)
                self.assertFalse(near)
                self.assertGreater(min(far.values()), 35)
            path = bench.Path(side, .5, .001, .01, True, 3)
            far, near = path.measure()
            self.assertAlmostEqual(sum(far[k]-near[k] for k in far)/len(far), 20, delta=1)


class TrainingTests(unittest.TestCase):
    def paths(self, dual):
        paths = [bench.Path(side, -.6, .001, .005, dual, 4, delay)
                 for side, delay in zip("CR", (8534, 3151))]
        for path in paths:
            path.train()
        return paths

    @staticmethod
    def mute(path, slots):
        receive = path.receive

        def damaged(symbols, width):
            for i, block in enumerate(receive(symbols, width), -52):
                yield (0.,) * width if i in slots else block
        path.receive = damaged

    def test_silence_and_noise_cannot_train(self):
        for noise in (0., .005):
            for side in "CR":
                path = bench.Path(side, 0., noise, noise, True, 17)
                if side == "C":
                    with self.assertRaisesRegex(msg.MessageError, "C-PILOT1"):
                        path.acquire_pilot()
                with self.assertRaisesRegex(msg.MessageError, "REVERB"):
                    path.train()

    def test_both_pilot_carriers_are_required(self):
        path = bench.Path("C", -.6, .001, .005, False, 8, 511)
        def a48_only(index):
            return dmt.synthesize({48: complex(1, 1 if ac.fext("C", index, False) else -1)}, .15)
        with patch.object(ac, "pilot", a48_only):
            with self.assertRaisesRegex(msg.MessageError, "carrier 64"):
                path.acquire_pilot()
        with patch.object(ac, "pilot", return_value=dmt.synthesize({64: 1}, .25)):
            with self.assertRaisesRegex(msg.MessageError, "A48"):
                path.acquire_pilot()

    def test_remote_responds_to_received_reversal(self):
        for dual in (False, True):
            down, up = self.paths(dual)
            self.assertEqual(bench.enter_exchange(down, up), 14)
            self.mute(down, range(-20, -17))
            self.assertEqual(bench.enter_exchange(down, up), 8)

    def test_turnaround_budget(self):
        down, up = self.paths(False)
        for delay in range(4, 14):
            length = bench.enter_exchange(down, up, delay)
            self.assertEqual(length, 18-delay)
            schedule = ac.remote_training(length)
            self.assertEqual(sum(n for _, n in schedule), 23805)
            self.assertEqual(schedule[-2], ("REVERB2", 3648-length))
        with self.assertRaisesRegex(msg.MessageError, "R-REVERB2 exceeded"):
            bench.enter_exchange(down, up, 14)

    def test_late_response_and_timeout(self):
        down, up = self.paths(False)
        self.mute(down, range(-20, -8))
        # Only -8 and -7 remain in FEXT. Confirmation at -7 permits six slots.
        self.assertEqual(bench.enter_exchange(down, up), 6)
        for side in "CR":
            down, up = self.paths(True)
            self.mute(down if side == "C" else up, range(-20, 0))
            with self.assertRaisesRegex(msg.MessageError, side + "-SEGUE1 acquisition timed out"):
                bench.enter_exchange(down, up)

    def test_early_or_interrupted_reversal(self):
        for index in (-21, -20):
            detector = bench.ReversalDetector("C", -20, -6)
            detector.push(-31, 1)
            detector.push(-30, 1)
            with self.assertRaises(msg.MessageError):
                detector.push(index, -1)
                detector.push(index+1, -1)
                detector.push(index+2, 1)


class RateTests(unittest.TestCase):
    def test_streaming_and_buffer_limits(self):
        converter = ac.Converter("C", 1, 2, 38, 16)
        pulled = []
        def source():
            for i in range(340):
                pulled.append(i)
                yield i.to_bytes(3, "little")
        decoded = converter.frames(converter.pack(source()))
        self.assertEqual(next(decoded), bytes(3))
        self.assertLess(len(pulled), 10)
        self.assertEqual(list(decoded), [i.to_bytes(3, "little") for i in range(1, 340)])
        self.assertTrue(all(v["ok"] for v in converter.delay().values()))
        self.assertFalse(ac.Converter("C", 1, 0, 27, 0).delay()["fast"]["ok"])
        with self.assertRaises(ValueError):
            ac.Converter("C", 0, 0, 0, 0)

    def test_fast_only_padding_in_four_fext_subframes(self):
        # 80 real bits per subframe. 3 FEXT need 27 each, 4 FEXT need
        # 20 each plus 7 dummy bits in each 27-bit slot (Cor.2).
        for side in "CR":
            converter = ac.Converter(side, 1, 0, 27, 0)
            frames = [b"\xff"] * 340
            words = list(converter.pack(frames))
            self.assertEqual(words.count((1<<20)-1), 96)
            self.assertEqual(words.count((1<<27)-1), 20)
            self.assertEqual(words.count((1<<26)-1), 10)
            self.assertEqual(words.count(0), 214)
            self.assertEqual(converter.unpack(words), tuple(frames))

    def test_mixed_buffers_with_non_octet_symbols(self):
        rng = random.Random(19)
        for side in "CR":
            for fast, inter, far, near in ((2, 3, 95, 8), (1, 2, 38, 16), (0, 7, 152, 0)):
                converter = ac.Converter(side, fast, inter, far, near)
                frames = tuple(rng.randbytes(fast + inter) for _ in range(340))
                words = list(converter.pack(frames))
                for i, slot in enumerate(converter.slots):
                    # Receiver must remove even nonzero gap and tail bits.
                    words[i] |= ((1 << (slot.fast_width-slot.fast))-1) << slot.fast
                    words[i] |= (1 << slot.width) - (1 << (slot.fast_width+slot.interleaved))
                self.assertEqual(converter.unpack(words), frames)
        for far in (94, 96):
            with self.assertRaises(ValueError):
                ac.Converter("C", 2, 3, far, 8)

    def test_control_layout_and_independent_bit_swaps(self):
        self.assertEqual(msg.bits_to_bytes(ac.R_MSG_RA.encode(bfast_max=0xabc)),
                         bytes(7) + bytes.fromhex("bc0a00"))
        far = (bl.Entry(3,512), bl.Entry(4,512)) + (bl.Entry(),)*29
        near = (bl.Entry(4,512), bl.Entry(3,512)) + (bl.Entry(),)*29
        tables = ac.Bitmaps("R", far, near)
        raw = bytes.fromhex("03200420") + bytes(58) + bytes.fromhex("04200320") + bytes(58)
        self.assertEqual(tables.encode(), raw)
        self.assertEqual(ac.Bitmaps.decode("R", raw), tables)
        request = bytes.fromhex("ff0101020282018102")
        self.assertEqual(tables.swap(request), ac.Bitmaps("R", near, far))
        with self.assertRaises(ValueError):
            tables.swap(oam.swap_request([(1,1),(0x82,1)]))
        self.assertEqual(ac.swap_activation(252, 3), 260)
        self.assertEqual(ac.swap_activation(255, 4), 265)

    def test_each_control_crc_identifies_the_failed_message(self):
        exercised = set()
        for side in "CR":
            path = bench.Path(side, 1., 0., 0., True, 5)
            path.train()
            groups = {"RATES1": (960 if side == "C" else 352, 48),
                      "MSG2": (32, 8), "B&G": (992 if side == "C" else 8160,)}
            groups.update({"RATES-RA": (960, 48)} if side == "C" else {"MSG-RA": (80, 8)})
            for name, lengths in groups.items():
                for field in bench.CONTROL_FIELDS[name]:
                    label = side + "-" + field
                    path.faults = {label}
                    with self.assertRaisesRegex(msg.MessageError, label + " CRC error"):
                        path.exchange(name, [[0]*length for length in lengths])
                    exercised.add(label)
        self.assertEqual(exercised, set(bench.CONTROL_MESSAGES))

    def test_corrupt_control_has_bad_crc(self):
        path = bench.Path("C", 1, 0, 0, True, 42)
        path.train()
        with self.assertRaisesRegex(msg.MessageError, "CRC"):
            path.exchange("B&G", [[0]*992], corrupt=70)

    def test_inverse_sync_and_sef(self):
        far = (bl.Entry(8,512),)*8 + (bl.Entry(),)*23
        maps = ac.Bitmaps("R", far, far)
        modem = ac.Hyperframe(maps, 0, 8)
        normal, inverse = modem.sync(137), modem.sync(68)
        self.assertEqual(inverse, {k: -z for k,z in normal.items()})
        wire = list(modem.transmit([bytes(8)]*340))
        bad = wire.copy()
        bad[68] = bad[137] = (0.,)*544
        gains = dict.fromkeys(normal, 1/64)
        modem.receive(bad, gains)
        self.assertTrue(modem.sef)
        modem.receive(wire, gains)
        self.assertFalse(modem.sef)
        table = list(far[:8]) + [bl.Entry()]*247
        table[63] = bl.Entry(0,512)
        down = ac.Hyperframe(ac.Bitmaps("C", tuple(table), tuple(table)), 0, 8)
        self.assertEqual(down.sync(206)[64], down.sync(275)[64])
        self.assertEqual(down.sync(206)[1], -down.sync(275)[1])


class ControlTests(unittest.TestCase):
    def test_pending_swap_counts_retries_and_conflicts_separately(self):
        state = bench.Control("R", swap=False)
        state.configure(None, None)
        request = oam.swap_request([(2, 1), (1, 2)])
        state.pending_tx = (260, None, request)
        conflict = oam.swap_request([(1, 1), (2, 2)])
        with patch.object(state.aoc_rx, "push", side_effect=[request, conflict, bytes([oam.AOC_UTC])]):
            for _ in range(3):
                state._aoc(0)
        self.assertEqual(state.swap_counts(), dict(upstream=dict(ack_repeated=1, refused=1),
                                                   downstream={}))
        self.assertEqual(state.pending_tx, (260, None, request))

    def test_lost_ack_retries_are_finite(self):
        state = bench.Control("C", swap=False)
        state.start_receive(data.framing(3, [0], [2], 0, 0, 0, 1), ())
        request = oam.swap_request([(2, 1), (1, 2)])
        state.outstanding = request, None, 0
        for _ in range(86):
            state.sync_symbol(None)
        self.assertEqual(list(state.aoc_tx.queue), [request, request])
        with self.assertRaisesRegex(bench.init.InitReset, "acknowledgement timeout"):
            state.sync_symbol(None)
        self.assertIsNone(state.outstanding)

    def test_next_slots_do_not_interrupt_fext_defect_streaks(self):
        state = maintenance.Maintenance("C", swap=False)
        state.start_receive(data.framing(3, [0], [2], 0, 0, 0, 1), ())
        for score in (0, None, None, None, 0):
            state.sync_symbol(score)
        self.assertTrue(state.defects["sef"])
        for score in (1, None, None, None, 1):
            state.sync_symbol(score)
        self.assertFalse(state.defects["sef"])
        self.assertEqual(state.rx_superframe, 10)

    def test_swap_over_aoc_moves_both_peers_on_spf_zero(self):
        controls = {"C": bench.Control("C", swap=False, eoc_script=(("read", 6),)),
                    "R": bench.Control("R", swap=False, registers={6: b"\x13"})}
        directions = []
        packet = bytes(range(256))*25
        for side, length, low in (("C", 255, 33), ("R", 31, 7)):
            path = bench.Path(side, 1., 0., 0., True, 1)
            path.attenuation = 0.
            table = [bl.Entry()] * length
            table[low-1:low+5] = [bl.Entry(4, 512)]*6
            if side == "C":
                table[63] = bl.Entry(0, 512)
            path.gains = dict.fromkeys(range(1, length+1), path.scale)
            maps = ac.Bitmaps(side, tuple(table), tuple(table))
            cfg = data.framing(3, [0], [2], 0, 0, 0, 1)
            link = bench.Bearer(path, cfg, maps, cfg, ac.Bitmaps.decode(side, maps.encode()),
                                (packet,), False, controls)
            directions.append(link)
        down, up = directions
        controls["C"].configure(down.tx, up.rx)
        controls["R"].configure(up.tx, down.rx)
        for _ in range(3):
            down.receive(down.send())
        controls["R"].request_swap(oam.swap_request([(0x82,33), (0x81,34)]))
        controls["C"].request_swap(oam.swap_request([(2,7), (1,8)]))
        for _ in range(12):
            for state in controls.values():
                state.boundary()
            a, b = down.send(), up.send()
            down.receive(a)
            up.receive(b)
        self.assertEqual(up.report()["eoc"], [(("read", 6), b"\x13")])
        self.assertEqual(down.tx.maps.near[32].bits, 3)
        self.assertEqual(down.tx.maps.near[33].bits, 5)
        self.assertEqual(down.tx.maps.far[32].bits, 4)
        self.assertEqual(down.tx.maps, down.rx.maps)
        self.assertEqual(up.tx.maps.far[6].bits, 3)
        self.assertEqual(up.tx.maps.far[7].bits, 5)
        self.assertEqual(up.tx.maps, up.rx.maps)
        for link in directions:
            self.assertEqual(link.delivered, [packet])
            applied = [when for role, action, when, _ in link.peer.swaps
                       if role == "receiver" and action == "applied"]
            sent = [when for role, action, when, _ in link.local.swaps
                    if role == "transmitter" and action == "applied"]
            self.assertEqual(applied, sent)
            self.assertEqual(len(applied), 1)
            self.assertEqual(applied[0] % 5, 0)
            self.assertGreaterEqual(applied[0], 48)


class LinkTests(unittest.TestCase):
    def test_control_crc_restarts_from_handshake(self):
        packets = ((b"downstream",), (b"upstream",))
        with patch.object(bench, "simulate_negotiation", wraps=bench.simulate_negotiation) as handshake:
            result = bench.run(*packets, faults={"C-MSG1"}, retries=1)
        self.assertEqual(handshake.call_count, 2)
        for stats, expected in zip(result, packets):
            self.assertEqual(stats["initialization_resets"], ("C-MSG1 CRC error",))
            self.assertEqual(stats["packets"], expected)
            self.assertEqual(stats["crc_errors"], 0)
        with self.assertRaisesRegex(bench.init.InitReset, "R-MSG1 CRC error"):
            bench.run(*packets, faults={"R-MSG1"})

    def test_handshake_timeout_exhausts_shared_retry_budget(self):
        timeout = bench.NegotiationTimeout("no transaction boundary", 1000)
        with patch.object(bench, "simulate_negotiation", side_effect=timeout) as handshake:
            with self.assertRaisesRegex(bench.init.InitReset, "after 3 attempt"):
                bench.run((), (), retries=2)
        self.assertEqual(handshake.call_count, 3)

    def test_pending_eoc_is_distinct_from_payload_failure(self):
        stats = dict(packets=(bytes(range(256)),), aal5_errors=0, sef=False, los=False,
                     crc_errors=0, uncorrectable=0, eoc=[])
        with patch.object(bench, "run", return_value=(stats.copy(), stats.copy())), \
                patch("sys.argv", ["bench", "--eoc-read", "6"]), \
                patch("sys.stdout", new_callable=io.StringIO) as output, \
                patch("sys.stderr", new_callable=io.StringIO) as errors:
            with self.assertRaises(SystemExit) as exit_status:
                bench.main()
        self.assertEqual(exit_status.exception.code, 1)
        self.assertEqual(output.getvalue().count("verified"), 2)
        self.assertIn("0 of 1 EOC reads", errors.getvalue())


    def test_stm_transport(self):
        for dual in (True, False):
            for stats in bench.run((), (), stm_mode=True, dual=dual, coded=not dual):
                size, errors = stats["stm"][0]
                self.assertGreater(size, 1000)
                self.assertEqual(errors, 0)
                self.assertEqual(set(stats["buffer_delay"]), {"interleaved"})
                self.assertTrue(stats["buffer_delay"]["interleaved"]["ok"])
                self.assertEqual(bool(stats["next_bits"]), dual)
                for key in ("crc_errors", "uncorrectable", "sef", "los"):
                    self.assertFalse(stats[key], key)
        with self.assertRaises(ValueError):
            bench.run((b"invalid",), (), stm_mode=True)

    def test_c43_through_exchange_to_payload(self):
        packets = ((bytes(range(256))*6, b"down"), (bytes(range(255,-1,-1)), b"up"))
        for dual in (True, False):
            with self.subTest(dual=dual):
                result = bench.run(*packets, dual=dual, coded=not dual, advance=False,
                                   delays=(8534, 3151), processing=(500, 700), turnaround=13)
                self.assertEqual(result[1]["training"]["SEGUE1"], 5)
                self.assertEqual(result[1]["exchange_symbols"] - result[0]["exchange_symbols"], 3*345)
                self.assertEqual([r["showtime_superframes"] for r in result], [20, 5])
                for expected, stats in zip(packets, result):
                    self.assertEqual(stats["packets"], expected)
                    self.assertEqual(bool(stats["next_bits"]), dual)
                    expected_atn = 3.1 if expected == packets[0] else 4.4
                    self.assertAlmostEqual(stats["test"]["attenuation"], expected_atn, delta=.2)
                    for key in ("aal5_errors", "hec_errors", "crc_errors", "uncorrectable", "sef", "los"):
                        self.assertFalse(stats[key], key)


if __name__ == "__main__":
    unittest.main()
