"""Optional native controls using the local build and verified images."""
from pathlib import Path
from unittest.mock import patch
import unittest

from ghs import frame, unframe
import ghs_vdsl2 as hs
import ptm_tc
import vdsl2_olr as olr
from vdsl2_pmstc import EocReceiver, eoc_frame
from tools.metanoia.vdsl2 import Central
from tools.metanoia import native

ROOT = Path(__file__).parent / 'specs/pdfs/dsl-co'
RUNNER = ROOT / 'metanoia-local/metaHandshake'
AWARD = ROOT / 'metanoia-local/award.b'
XENOS = ROOT / 'public-archives/planet-xenos-v1416c4-firmware_package.b'


@unittest.skipUnless(all(p.is_file() for p in (RUNNER, AWARD, XENOS)),
                     'local Metanoia images and metaHandshake required')
class NativeSelection(unittest.TestCase):
    def check_ptm(self, clock, ports):
        # Cross-connect only the bearer FIFOs. Compare every output
        # codeword with the independent encoder before injecting a fault.
        expected = [[], []]
        errors = 0
        for size, damage in [(64, False), (125, False), (126, False),
                             (257, True), (257, False), (1518, False)]:
            references = [ptm_tc.Transmitter(), ptm_tc.Transmitter()]
            for i, port in enumerate(ports):
                packet = native.ethernet_frame(size, i)
                port.ethernet.send(packet)
                references[i].send(packet)
                if not damage:
                    expected[1-i].append(packet)
            for tick in range(size//240 + 3):
                next(clock)
                for i, port in enumerate(ports):
                    wire = port.ethernet.take(260)
                    self.assertEqual(wire, ptm_tc.to_bearer(references[i].take(260)))
                    if damage and tick == 0:
                        wire = wire[:19] + bytes([wire[19] ^ 1]) + wire[20:]
                    ports[1-i].ethernet.rx.extend(wire)
            errors += int(damage)
            for i, port in enumerate(ports):
                self.assertEqual(port.ethernet.delivered, expected[i])
                self.assertEqual(port.ethernet.rejected, errors)

    def check_sync(self, peer, history, xenos):
        # Occupy P:c000 so any attempt to install the extension fails.
        with patch.object(peer, "image", peer.image + "\nc000 1\n"), native.clocked(peer, history) as endpoint:
            _, host, receive = endpoint
            idle = "0f" + "00"*64
            for start in range(0, 52000, 100):
                batch = []
                for n in range(start+1, start+101):
                    data = idle*2 if n == 12001 else "-"
                    batch.append(f"{250*n} - - 0 {data}\n")
                host.sendall("".join(batch).encode())
                for _ in batch:
                    receive()
                if start+100 == 12000:
                    self.assertEqual(native.rtl_status(endpoint),
                                     (12000, 0, int(not xenos), 3, 0, int(xenos)))
                if start+100 == 48000:
                    self.assertEqual(native.rtl_status(endpoint)[:5],
                                     (48000, 1, int(not xenos), 0, 9))
            self.assertEqual(native.rtl_status(endpoint), (52000, 1, 0, 0, 10, int(xenos)))

    def test_firmware_showtime(self):
        for image in (AWARD, XENOS):
            with self.subTest(image=image.name):
                central = Central(RUNNER, image.read_bytes())
                remote = native.Remote(RUNNER, AWARD.read_bytes())
                native.handshake(central, remote)
                with patch.object(ptm_tc, "Transmitter", side_effect=AssertionError("host PTM TX")), \
                        patch.object(ptm_tc, "Receiver", side_effect=AssertionError("host PTM RX")):
                    native.discover(central, remote, showtime=True, mode="extension", clock_symbols=32, ptm_only=True)
                    # Keep Ethernet flowing past the HDLC probes and across
                    # multiple PMS-TC superframes with no host PTM codec.
                    histories = native.discover(central, remote, showtime=True, clock_symbols=1024)
                native.discover(central, remote, showtime=True, clock_symbols=520, ptm_only=True, mode="board")
                self.check_sync(central, histories[0], image == XENOS)
                if image == AWARD:
                    self.check_sync(remote, histories[1], False)
                profile = native.phy.g993_2("17a", "998ADE17", us0=False)
                with native.clocked(central, histories[0]) as ot, native.clocked(remote, histories[1]) as rt:
                    ports = native.PacketPort(), native.PacketPort()
                    clock = native.symbol_clock((ot, rt), profile, ports)
                    # Both timers roll through the 257-symbol superframe.
                    checkpoints = {1: (255, 252), 253: (3, 1), 257: (1, 3),
                                   261: (52, 54), 514: (1, 3)}
                    for n in range(1, 515):
                        elapsed, counts, timers = next(clock)
                        self.assertEqual(elapsed, 250 * n)
                        self.assertEqual(timers[0], timers[1])
                        if n in checkpoints:
                            self.assertEqual(timers[0], checkpoints[n])
                    self.assertTrue(all(c > 100_000 for c in counts))
                    # Isolate the two guest HDLC engines from the DMT path.
                    # Force escaping and ring wraps in both directions.
                    for damage in (True, False):
                        packets = [bytes([i, 0x7d, 0x7e]) + bytes(range(256)) for i in (5, 9)]
                        wire = [bytearray(), bytearray()]
                        for port, packet in zip(ports, packets):
                            port.send(packet)
                        for _ in range(32):
                            next(clock)
                            for i, port in enumerate(ports):
                                chunk = bytearray(port.wire)
                                if damage and not wire[i] and chunk:
                                    chunk[4] ^= 1
                                wire[i].extend(chunk)
                                ports[1-i].push(chunk)
                        for i, port in enumerate(ports):
                            reference = frame(b"\xff\x03" + packets[i])[1:]
                            if damage:
                                self.assertNotEqual(wire[i], reference)
                                self.assertEqual(port.delivered, [])
                            else:
                                self.assertEqual(wire[i], reference)
                                self.assertEqual(port.delivered, [packets[1-i]])
                    self.check_ptm(clock, ports)
                    for port in ports:
                        port.ethernet.rx[:] = bytes(130)
                    next(clock)
                    for endpoint in (ot, rt):
                        self.assertEqual(native.rtl_status(endpoint)[1], 0)
                    for port in ports:
                        port.ethernet.rx.extend(port.ethernet.take(130))
                    next(clock)
                    for endpoint in (ot, rt):
                        self.assertEqual(native.rtl_status(endpoint)[1], 1)
                with native.clocked(central, histories[0], mode="board") as ot, \
                        native.clocked(remote, histories[1], mode="board") as rt:
                    ports = native.PacketPort(mode="board"), native.PacketPort(mode="board")
                    self.check_ptm(native.symbol_clock((ot, rt), profile, ports), ports)
                    for port in ports:
                        self.assertEqual(port.ethernet.checksums, 12)
                        self.assertEqual(port.ethernet.decoder.packets, [])
                with native.clocked(central, histories[0], mode="extension") as ot, \
                        native.clocked(remote, histories[1], mode="extension") as rt:
                    ports = native.PacketPort(mode="extension"), native.PacketPort(mode="extension")
                    self.check_ptm(native.symbol_clock((ot, rt), profile, ports), ports)
                # A skipped first deadline or a vector replaced by NOPs
                # must fail even though SHOWTIME entry itself succeeded.
                for peer, frames, vector, failure in (
                        (central, histories[0], None, 56),
                        (central, histories[0], 0x36, 57),
                        (remote, histories[1], 0x18, 58)):
                    image_data = peer.image
                    if vector:
                        image_data += f"\n{vector:x} 0\n{vector+1:x} 0\n"
                    with patch.object(peer, "image", image_data), self.assertRaisesRegex(
                            RuntimeError, f"exit {failure}$"):
                        with native.clocked(peer, frames) as (_, host, receive):
                            host.sendall(b"250\n" if vector else b"500\n")
                            receive()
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

                    # NOP the timer store in the replay image only. The two
                    # central images use a two-word absolute store, RT uses
                    # a one-word store after checking its last R-PMD segment.
                    if endpoint is remote:
                        endpoint.image += "bc33 0\n"
                        failure = 33
                    else:
                        store = 0x5625 if image == AWARD else 0x5805
                        endpoint.image += f"{store:x} 0\n{store+1:x} 0\n"
                        failure = 50
                    with self.assertRaisesRegex(RuntimeError, f"DSP exit {failure}\\n"):
                        native.replay(endpoint, "--discovery=" + ",".join(frames) + ",")

    def test_award_firmware_stages_type1_bit_swap(self):
        image = AWARD.read_bytes()
        central, remote = Central(RUNNER, image), native.Remote(RUNNER, image)
        native.handshake(central, remote)
        _, history = native.discover(central, remote, showtime=True,
                                     clock_symbols=32, ptm_only=True)
        with native.clocked(remote, history) as (_, host, receive):
            def query(command):
                host.sendall(command + b"\n")
                label, *words = receive().split()
                self.assertEqual(label, command.decode())
                return words

            def txmap():
                return [int(word, 16) for word in query(b"TXMAP")]

            host.sendall(b"OLR\n")
            self.assertEqual(receive().split(), ["OLR", "READY"])
            before = txmap()
            # The Award RT fixture's first two upstream tones are 870/871.
            self.assertEqual(before[:2], [0xe200, 0xe200])
            request = olr.request_type1([(870, 0x200, 13), (871, 0x200, 15)])
            valid = eoc_frame(request, priority="high")
            bad = bytearray(valid)
            bad[7] ^= 1  # corrupt the body without updating its FCS
            self.assertEqual(query(b"EOC"), ["0", "-"])
            for symbol in range(1, 33):
                wire = bad.hex() if symbol == 6 else valid.hex() if symbol == 12 else "-"
                host.sendall(f"{symbol*250} {wire} - 0 -\n".encode())
                self.assertEqual(receive().split()[:2], ["CLOCK", str(symbol*250)])
                if symbol <= 12:
                    self.assertEqual(txmap(), before)
                if symbol == 11:
                    self.assertEqual(query(b"EOC"), ["0", "-"])
                if symbol == 12:
                    self.assertEqual(query(b"EOC"), ["1", (b"\0\0" + request).hex()])
            after = txmap()
            # No host table write. Guest preparation moved exactly one bit;
            # this RAM readback does not prove Syncflag or on-wire activation.
            self.assertEqual(after, [0xd200, 0xf200] + before[2:])

    def test_award_ot_sync_detector_inputs(self):
        image = AWARD.read_bytes()
        central, remote = Central(RUNNER, image), native.Remote(RUNNER, image)
        native.handshake(central, remote)
        histories = native.discover(central, remote, showtime=True, clock_symbols=32, ptm_only=True)
        with native.clocked(central, histories[0]) as ot:
            native.enable_olr(ot)
            # The line memory behind Y:ffffcd/cc keeps what the guest wrote
            # during its replay instead of discarding it.
            self.assertEqual(native.line_words(ot, 0x1081b9), [0xb8000])
            self.assertEqual(native.line_words(ot, 0x1081c1, 17)[::8], [0x170000, 0x228000, 0xffff00])
            # The OT Sync detector at P:3675 has no inputs yet: the line
            # flag Y:a bit 1 never arms it, the tables at X:4060 are empty,
            # and the skipped receive allocator (P:2859) left both its tone
            # count (X:7f50) and detection tone count (X:351c) at zero.
            self.assertEqual(native.peek(ot, "Y", 0xa)[0] & 2, 0)
            self.assertEqual(native.peek(ot, "X", 0x4060, 2), [0, 0])
            self.assertEqual(native.peek(ot, "X", 0x351c), [0])
            self.assertEqual(native.peek(ot, "X", 0x7f50), [0])
            # The receive table the host supplied is present.
            self.assertEqual(native.peek(ot, "X", 0x3287), [128])
            self.assertEqual(native.peek(ot, "X", 0x183c, 4), [0xe200, 0xe200, 0xe200, 0xd200])

    def test_award_ot_allocates_upstream_bits(self):
        image = AWARD.read_bytes()
        central, remote = Central(RUNNER, image), native.Remote(RUNNER, image)
        native.handshake(central, remote)
        # The bench supplies only the SNR estimate. The OT guest allocator
        # chooses the framing and spreads its L over the tones; training
        # checks that the RT parsed the same framing and table from O-PMS
        # and O-PMD, and SHOWTIME carries Ethernet over the upstream sample
        # model using them, through the 40-deep interleaver.
        histories = native.discover(central, remote, showtime=True, clock_symbols=256,
                                    ptm_only=True, guest_loading=True)
        with native.clocked(central, histories[0]) as ot, native.clocked(remote, histories[1]) as rt:
            # B0 B1 T G F M L R I D in the framing record at X:3461. The
            # bench's own choice for this line was L = 1724 with D = 1.
            self.assertEqual([native.peek(ot, "X", 0x3461 + offset)[0]
                              for offset in (30, 31, 22, 23, 58, 24, 47, 27, 32, 33)],
                             [110, 0, 3, 1, 10, 1, 1904, 16, 127, 60])
            table = native.peek(ot, "X", 0x183c, 128)
            rt[1].sendall(b"TXMAP\n")
            label, *words = rt[2]().split()
            self.assertEqual(label, "TXMAP")
            self.assertEqual([int(w, 16) for w in words[:128]], table)
            bits = [w >> 12 for w in table]
            self.assertEqual(sum(bits), 1904)
            # The estimate is about 76 dB on every tone, so all but the
            # first four tones (870-873, 11 bits) carry the 15-bit maximum.
            self.assertEqual(bits, [11] * 4 + [15] * 124)
            # The allocator's counts exist for the Sync detector builder.
            self.assertEqual(native.peek(ot, "X", 0x7f50), [128])
            self.assertEqual(native.peek(ot, "X", 0x351c), [sum(1 for b in bits if b)])
            # With the quadrant scrambler flag set (the replay skips the
            # state step that sets it) the allocation also builds the Sync
            # detector tables (P:7891), which the runner commits as the
            # SHOWTIME entry does: five tones, threshold 5, the expected bit
            # pairs for all-ones and all-zeros Sync frames, and the tone
            # positions (upstream tones 874-878, the first 15-bit tones).
            self.assertEqual(native.peek(ot, "X", 0x4060, 13),
                             [5, 5, 0x3a8, 0xfffc57, 0x3a8, 0xfffc57, 0xab, 0xffff54,
                              4, 5, 6, 7, 8])
            # The commit fetched each tone's hardware index from the line
            # engine's tone map (identity, as boot line init writes it).
            self.assertEqual(native.peek(ot, "X", 0x4090, 5), [4, 5, 6, 7, 8])

    def test_award_ot_detects_upstream_sync_symbols(self):
        image = AWARD.read_bytes()
        central, remote = Central(RUNNER, image), native.Remote(RUNNER, image)
        native.handshake(central, remote)
        histories = native.discover(central, remote, showtime=True, clock_symbols=256,
                                    ptm_only=True, guest_loading=True)
        profile = native.phy.g993_2("17a", "998ADE17", us0=False)
        loop = native.g9961.Loop("500 m", [("section", 26, 500)])
        down, up = [native.v.StreamLine(direction, loop, 0, -140, seed, profile)
                    for direction, seed in (("down", 19), ("up", 93))]
        us = range(870, 998)
        with native.clocked(central, histories[0]) as ot, native.clocked(remote, histories[1]) as rt:
            native.enable_olr(ot)
            native.publish_feq(ot, up, us)
            ports = native.PacketPort(), native.PacketPort()
            for port in ports:
                port.ethernet.enabled = True
            clock = native.symbol_clock((ot, rt), profile, ports)
            # Sync symbols go out at each transmitter's own slot. The OT's
            # line memory receives the upstream Sync symbol's FFT output.
            paths = (native.payload(down, ot[0], range(33, 161), None, *ports, slots=ot),
                     native.payload(up, rt[0], us, None, *reversed(ports), slots=rt, fft=ot))
            detections = []
            for n in range(1, 520):
                next(clock)
                for path in paths:
                    next(path)
                if n in (255, 256, 512, 513):
                    detections.append((n, native.peek(ot, "Y", 0xa)[0] & 2,
                                       native.peek(ot, "X", 0x407a, 2),
                                       native.peek(ot, "X", 0x14)[0] & 0xf0000))
            # The OT latches its Sync slot (X:a bit 1) into Y:a, its line
            # service arms the detector (X:17 bit 4), and on the next symbol
            # P:3675 equalizes the five tones: all five match the all-ones
            # pattern (X:407b), Sync is present (X:14 bit 16), the polarity
            # is ones (bit 17) and equals the expected one (bit 18): no
            # Syncflag (bit 19) and no polarity error count (X:4095).
            self.assertEqual(detections, [(255, 2, [0, 0], 0x40000), (256, 0, [0, 5], 0x70000),
                                          (512, 2, [0, 5], 0x70000), (513, 0, [0, 5], 0x70000)])
            self.assertEqual(native.peek(ot, "X", 0x4095), [0])

    def test_award_ot_follows_upstream_bit_swap(self):
        image = AWARD.read_bytes()
        central, remote = Central(RUNNER, image), native.Remote(RUNNER, image)
        native.handshake(central, remote)
        histories = native.discover(central, remote, showtime=True, clock_symbols=256,
                                    ptm_only=True, guest_loading=True)
        profile = native.phy.g993_2("17a", "998ADE17", us0=False)
        loop = native.g9961.Loop("500 m", [("section", 26, 500)])
        down, up = [native.v.StreamLine(direction, loop, 0, -140, seed, profile)
                    for direction, seed in (("down", 19), ("up", 93))]
        us = range(870, 998)
        # Move one bit from a 15-bit tone to an 11-bit edge tone.
        changes = [(886, 0x1b4, 14), (870, 0x199, 12)]
        request = olr.request_type1(changes)
        with native.clocked(central, histories[0]) as ot, native.clocked(remote, histories[1]) as rt:
            table = native.peek(ot, "X", 0x183c, 128)
            self.assertEqual([table[k - 870] for k in (886, 870)], [0xf1b4, 0xb199])
            native.enable_olr(ot)
            native.publish_olr_plan(ot, changes)
            native.publish_feq(ot, up, us)
            ports = native.PacketPort(), native.PacketPort()
            for port in ports:
                port.ethernet.enabled = True
            clock = native.symbol_clock((ot, rt), profile, ports)
            swap = native.FirmwareTxSwap(rt, request, profile, slot_driven=True)
            bank = native.GuestRxBank(ot, profile)
            paths = (native.payload(down, ot[0], range(33, 161), None, *ports, slots=ot),
                     native.payload(up, rt[0], us, None, *reversed(ports), swap=swap,
                                    slots=rt, fft=ot, rx=bank))
            seen = {}
            for n in range(1, 1290):
                next(clock)
                for path in paths:
                    next(path)
                if n in (1026, 1027, 1035, 1036, 1284):
                    seen[n] = (native.peek(ot, "Y", 0xa)[0] & 0x1c0,
                               native.peek(ot, "X", 0x407a, 2),
                               native.peek(ot, "X", 0x14)[0] & 0xf8000,
                               native.peek(ot, "X", 0x3a59)[0],
                               native.peek(ot, "X", 0x3a5a)[0])
            # The RT answers the OT guest's request with a Syncflag at its
            # slot (1025) and switches at Syncflag + 10 (1035).
            self.assertEqual(swap.commands, [(1009, 0), (1266, 0)])
            self.assertEqual(swap.syncflag, 1025)
            self.assertEqual((swap.tx_switch, bank.switches), (1035, [1035]))
            self.assertEqual(bank.table, swap._tx_table)
            # The OT's detector sees all five tones flip to the all-zeros
            # pattern two ticks later. It flags the Syncflag (X:14 bit 19),
            # flips its expected polarity (bit 18) and starts its receive
            # switch countdowns: X:3a59 in the line service and X:3a5a in
            # the ESAI symbol service. On the tick they expire, P:3836
            # toggles Y:a bits 6 and 7 (receive bank) and P:5ddf toggles
            # bit 8 (detector table set); with the same two-tick pipeline
            # that is line symbol 1035. The next Sync keeps the zeros
            # polarity: no second flag.
            self.assertEqual(seen, {
                1026: (0x100, [0, 5], 0x70000, 0, 0),
                1027: (0x100, [5, 0], 0x98000, 9, 9),
                1035: (0x100, [5, 0], 0x98000, 1, 1),
                1036: (0xc0, [5, 0], 0x90000, 0, 0),
                1284: (0xc0, [5, 0], 0x10000, 0, 0)})
            self.assertEqual(native.peek(ot, "X", 0x4095), [0])
            # P:ad03, scheduled after the Syncflag, rebuilt the OT's receive
            # bit table (at tick 1031, before the bank toggle).
            table = native.peek(ot, "X", 0x183c, 128)
            self.assertEqual([table[k - 870] for k in (886, 870)], [0xe1b4, 0xc199])
            self.assertEqual(native.peek(ot, "X", 0x2d, 2), [0x643b, 0x643b])
            # The loss-of-signal monitor (P:3989) ran on every symbol from
            # the power meter: three 400-symbol windows, a baseline from the
            # first (X:3b2f), signal present (X:3cd8 bit 7) and no fatal
            # error in the log (X:6d52).
            self.assertEqual(native.peek(ot, "X", 0x3b32), [40000])
            self.assertGreater(native.peek(ot, "X", 0x3b2f)[0], 0)
            self.assertTrue(native.peek(ot, "X", 0x3cd8)[0] & 0x80)
            self.assertEqual(native.peek(ot, "X", 0x6d52), [0])

    def test_award_firmware_bit_swap_over_sample_line(self):
        image = AWARD.read_bytes()
        central, remote = Central(RUNNER, image), native.Remote(RUNNER, image)
        native.handshake(central, remote)
        # The OT guest allocates upstream, which also builds and commits its
        # Sync detector tables.
        histories = native.discover(central, remote, showtime=True, clock_symbols=256,
                                    ptm_only=True, guest_loading=True)
        profile = native.phy.g993_2("17a", "998ADE17", us0=False)
        loop = native.g9961.Loop("500 m", [("section", 26, 500)])
        down, up = [native.v.StreamLine(direction, loop, 0, -140, seed, profile)
                    for direction, seed in (("down", 19), ("up", 93))]
        us = range(870, 998)
        # Move one bit from a 15-bit tone to an 11-bit edge tone.
        changes = [(886, 0x1b4, 14), (870, 0x199, 12)]
        # The guest serializes its rows in tone order.
        request = olr.request_type1(sorted(changes))
        with native.clocked(central, histories[0]) as ot, native.clocked(remote, histories[1]) as rt:
            native.enable_olr(ot)
            native.publish_olr_plan(ot, changes)
            native.publish_feq(ot, up, us)
            ports = native.PacketPort(), native.PacketPort()
            for port in ports:
                port.ethernet.enabled = True
            clock = native.symbol_clock((ot, rt), profile, ports)
            # The bench correlates no Sync symbols: the OT guest's detector
            # finds the Syncflag and its bank switch selects the receive map.
            swap = native.FirmwareTxSwap(rt, request, profile, slot_driven=True)
            bank = native.GuestRxBank(ot, profile)
            paths = (native.payload(down, ot[0], range(33, 161), None, *ports, slots=ot),
                     native.payload(up, rt[0], us, None, *reversed(ports), swap=swap,
                                    slots=rt, fft=ot, rx=bank))
            before, across, after = [native.ethernet_frame(1518, 1, seq) for seq in range(3)]
            request_wire = bytearray()
            detector = {}
            accepted = None
            for n in range(1, 1300):
                if n == 1:
                    ports[1].ethernet.send(before)
                if swap.syncflag is not None and n == swap.syncflag + 7:
                    ports[1].ethernet.send(across)
                if bank.switches and n == bank.switches[0] + 16:
                    ports[1].ethernet.send(after)
                next(clock)
                request_wire.extend(ports[0].wire)
                for path in paths:
                    next(path)
                if accepted is None:
                    rt[1].sendall(b"EOC\n")
                    if rt[2]().split()[-1] == (b"\0\0" + request).hex():
                        accepted = n
                if n in (1026, 1027):
                    detector[n] = (native.peek(ot, "X", 0x407a, 2),
                                   native.peek(ot, "X", 0x14)[0] & 0xf8000,
                                   native.peek(ot, "X", 0x3a59)[0])
                if not bank.switches:
                    self.assertLess(len(ports[0].ethernet.delivered), 2)
                if len(ports[0].ethernet.delivered) == 3:
                    break
            # The OT guest framed the request and the RT guest received it
            # before commanding the flipped Sync.
            self.assertIn(eoc_frame(request, priority="high"), request_wire)
            self.assertIsNotNone(accepted)
            self.assertLess(accepted, swap.commands[0][0])
            # Slot-driven line: Sync goes out at the RT firmware's own slot
            # (X:a bit 1, every 257 symbols from tick 254) with the polarity of
            # its latest Sync command. The RT commands the flip at 1009 and
            # writes its bank select at 1019, each 16 symbols before the
            # line event; the line engine applies the bank at the switch point.
            self.assertEqual(swap.commands, [(1009, 0)])
            self.assertEqual(swap.syncflag, 1025)
            self.assertEqual(swap.bank_write, 1019)
            self.assertEqual(swap.tx_switch, swap.syncflag + 1 + olr.SWITCH_SYMBOL)
            # The OT guest detects the Syncflag itself two ticks after it is
            # sent: all five detector tones flip to the all-zeros pattern, it
            # sets X:14 bits 15 and 19, flips its expected polarity (bit 18)
            # and starts the receive switch countdown X:3a59. It counts no
            # unexpected flip.
            self.assertEqual(detector, {1026: ([0, 5], 0x70000, 0),
                                        1027: ([5, 0], 0x98000, 9)})
            self.assertEqual(native.peek(ot, "X", 0x4095), [0])
            # Its countdown expires and P:3836 toggles the receive bank
            # selects at tick 1036, which applies from line symbol 1035: the
            # RT's transmit switch. The OT's receive bit table at that point
            # is the transmitted one.
            self.assertEqual(bank.switches, [swap.tx_switch])
            self.assertEqual(bank.table, swap._tx_table)
            table = native.peek(ot, "X", 0x183c, 128)
            self.assertEqual([table[k - 870] for k in (886, 870)], [0xe1b4, 0xc199])
            self.assertEqual(ports[0].ethernet.delivered, [before, across, after])
            self.assertEqual(ports[0].ethernet.rejected, 0)

    def test_award_ot_transmits_downstream_bit_swap(self):
        image = AWARD.read_bytes()
        central, remote = Central(RUNNER, image), native.Remote(RUNNER, image)
        native.handshake(central, remote)
        # The RT allocates downstream (11 bits on tones 33-36, 15 elsewhere)
        # and commits its Sync detector tables from that loading.
        histories = native.discover(central, remote, showtime=True, clock_symbols=256,
                                    ptm_only=True, guest_loading="down")
        profile = native.phy.g993_2("17a", "998ADE17", us0=False)
        loop = native.g9961.Loop("500 m", [("section", 26, 500)])
        down, up = [native.v.StreamLine(direction, loop, 0, -140, seed, profile)
                    for direction, seed in (("down", 19), ("up", 93))]
        ds, us = range(33, 161), range(870, 998)
        # Move one bit from tone 48 (15 bits) onto tone 33 (11 bits). The
        # RT's detector switches only for its own pending request, so the
        # RT guest requests it through its planner hand-off.
        changes = [(33, 0x80, 12), (48, 0x80, 14)]
        request = olr.request_type1(changes)
        with native.clocked(central, histories[0]) as ot, native.clocked(remote, histories[1]) as rt:
            staged = native.peek(ot, "X", 0x183b)[0]
            before = native.peek(ot, "X", staged, 128)
            self.assertEqual(before, native.peek(rt, "X", 0x18bc, 128))
            self.assertEqual([before[k - 33] for k in (33, 48)], [0xb080, 0xf080])
            native.enable_olr(rt)
            native.publish_olr_plan(rt, changes)
            native.publish_feq(rt, down, ds)
            ports = native.PacketPort(), native.PacketPort()
            for port in ports:
                port.ethernet.enabled = True
            clock = native.symbol_clock((ot, rt), profile, ports)
            swap = native.FirmwareTxSwap(ot, request, profile, slot_driven=True)
            bank = native.GuestRxBank(rt, profile)
            paths = (native.payload(down, ot[0], ds, None, *ports, swap=swap, slots=ot, fft=rt,
                                    rx=bank),
                     native.payload(up, rt[0], us, None, *reversed(ports), slots=rt))
            frames = [native.ethernet_frame(1518, 0, seq) for seq in range(3)]
            for n in range(1, 800):
                if n == 1:
                    ports[0].ethernet.send(frames[0])
                if swap.syncflag is not None and n == swap.syncflag + 7:
                    ports[0].ethernet.send(frames[1])
                if bank.switches and n == bank.switches[0] + 16:
                    ports[0].ethernet.send(frames[2])
                next(clock)
                for path in paths:
                    next(path)
                if len(ports[1].ethernet.delivered) == 3:
                    break
            ot[1].sendall(b"EOC\n")
            self.assertEqual(ot[2]().split()[-1], (b"\0\0" + request).hex())
            # The OT's OLR task (P:ad99) staged the change in its working
            # table, and no EOC reply: the Syncflag is the acceptance.
            after = native.peek(ot, "X", staged, 128)
            self.assertEqual([after[k - 33] for k in (33, 48)], [0xc080, 0xe080])
            self.assertEqual([i for i, (a, b) in enumerate(zip(before, after)) if a != b],
                             [0, 15])
            # The task set X:14 bit 11; the next Sync handler (P:68c6)
            # toggled the transmit polarity, bit 14, and the OT wrote the
            # flipped Sync command 2 symbols after its slot (254). It wrote
            # the new PHY table and bank select at 266. On the slot-driven
            # line the command applies at the next slot (511) and the bank
            # at the switch point.
            self.assertEqual(swap.commands, [(256, 0), (513, 0)])
            self.assertEqual(swap.syncflag, 511)
            self.assertEqual(swap.bank_write, 266)
            self.assertEqual(swap.tx_switch, swap.syncflag + 1 + olr.SWITCH_SYMBOL)
            self.assertEqual([(k, swap._tx_table[k-1].bits) for k in (33, 34, 48, 49)],
                             [(33, 12), (34, 11), (48, 14), (49, 15)])
            self.assertFalse(native.peek(ot, "X", 0x14)[0] & 0x4000)
            # The RT detected the Syncflag itself and switched its receive
            # bank from the same symbol, to the transmitted table.
            self.assertEqual(bank.switches, [swap.tx_switch])
            self.assertEqual(bank.table, swap._tx_table)
            self.assertEqual(native.peek(rt, "X", 0x4096), [0])
            self.assertEqual(ports[1].ethernet.delivered, frames)
            self.assertEqual(ports[1].ethernet.rejected, 0)

    def test_award_rt_follows_downstream_bit_swap(self):
        image = AWARD.read_bytes()
        central, remote = Central(RUNNER, image), native.Remote(RUNNER, image)
        native.handshake(central, remote)
        # The RT allocates the downstream bits itself (P:2595) and builds and
        # commits its Sync detector tables from them.
        histories = native.discover(central, remote, showtime=True, clock_symbols=256,
                                    ptm_only=True, guest_loading="down")
        profile = native.phy.g993_2("17a", "998ADE17", us0=False)
        loop = native.g9961.Loop("500 m", [("section", 26, 500)])
        down, up = [native.v.StreamLine(direction, loop, 0, -140, seed, profile)
                    for direction, seed in (("down", 19), ("up", 93))]
        ds, us = range(33, 161), range(870, 998)
        # Move one bit from tone 47 (15 bits) to tone 34 (11 bits).
        changes = [(34, 0x80, 12), (47, 0x80, 14)]
        request = olr.request_type1(changes)
        with native.clocked(central, histories[0]) as ot, native.clocked(remote, histories[1]) as rt:
            table = native.peek(rt, "X", 0x18bc, 128)
            self.assertEqual([table[k - 33] for k in (34, 47)], [0xb080, 0xf080])
            self.assertEqual(native.peek(rt, "X", 0x4061, 2), [5, 5])
            # Detector tones 37-41, the first 15-bit tones.
            self.assertEqual(native.peek(rt, "X", 0x4069, 5), [4, 5, 6, 7, 8])
            native.enable_olr(rt)
            native.publish_olr_plan(rt, changes)
            native.publish_feq(rt, down, ds)
            ports = native.PacketPort(), native.PacketPort()
            for port in ports:
                port.ethernet.enabled = True
            clock = native.symbol_clock((ot, rt), profile, ports)
            # The bench correlates no Sync symbols: the RT guest's detector
            # finds the Syncflag and its bank switch selects the receive map.
            swap = native.FirmwareTxSwap(ot, request, profile, slot_driven=True)
            bank = native.GuestRxBank(rt, profile)
            paths = (native.payload(down, ot[0], ds, None, *ports, swap=swap, slots=ot, fft=rt,
                                    rx=bank),
                     native.payload(up, rt[0], us, None, *reversed(ports), slots=rt))
            frames = [native.ethernet_frame(1518, 0, seq) for seq in range(3)]
            request_wire = bytearray()
            seen = {}
            for n in range(1, 800):
                if n == 1:
                    ports[0].ethernet.send(frames[0])
                if swap.syncflag is not None and n == swap.syncflag + 7:
                    ports[0].ethernet.send(frames[1])
                if bank.switches and n == bank.switches[0] + 16:
                    ports[0].ethernet.send(frames[2])
                next(clock)
                request_wire.extend(ports[1].wire)
                for path in paths:
                    next(path)
                if n in (512, 513, 521, 522, 770):
                    seen[n] = (native.peek(rt, "Y", 0xa)[0] & 0x1c0,
                               native.peek(rt, "X", 0x407b, 2),
                               native.peek(rt, "X", 0x14)[0] & 0xf8000)
                if n >= 770 and len(ports[1].ethernet.delivered) == 3:
                    break
            # The RT guest serialized and framed the request itself; the OT
            # accepted it, so its Syncflag below is the only reply.
            self.assertIn(eoc_frame(request, priority="high"), request_wire)
            # The OT transmits the Syncflag at its slot 511 and switches at 521.
            self.assertEqual(swap.commands, [(256, 0), (513, 0), (770, 0)])
            self.assertEqual((swap.syncflag, swap.tx_switch, bank.switches), (511, 521, [521]))
            # The RT detector sees all five tones flip to the zeros pattern
            # two ticks later. With its own request pending it flags the
            # Syncflag (X:14 bit 19) and flips its expected polarity (bit 18)
            # instead of counting an unexpected flip. Its receive bank
            # (Y:a bits 6 and 7) toggles at tick 522, line symbol 521. The
            # next Sync keeps the zeros polarity: no second flag.
            self.assertEqual(seen, {
                512: (0x100, [0, 5], 0x70000),
                513: (0x100, [5, 0], 0x98000),
                521: (0x100, [5, 0], 0x98000),
                522: (0xc0, [5, 0], 0x90000),
                770: (0xc0, [5, 0], 0x10000)})
            self.assertEqual(native.peek(rt, "X", 0x4096), [0])
            # P:b09b, scheduled after the Syncflag, rebuilt the RT's receive
            # bit table at tick 517, before the toggle. The receive model
            # demaps with it from symbol 521: the OT's transmitted table.
            self.assertEqual(bank.table, swap._tx_table)
            table = native.peek(rt, "X", 0x18bc, 128)
            self.assertEqual([table[k - 33] for k in (34, 47)], [0xc080, 0xe080])
            self.assertEqual(native.peek(rt, "X", 0x2d, 2), [0x694d, 0x694d])
            # The RT's loss-of-signal monitor ran without a fatal error.
            self.assertEqual(native.peek(rt, "X", 0x3b2f), [40000])
            self.assertTrue(native.peek(rt, "X", 0x3cd9)[0] & 0x80)
            self.assertEqual(native.peek(rt, "X", 0x6d52), [0])
            self.assertEqual(ports[1].ethernet.delivered, frames)
            self.assertEqual(ports[1].ethernet.rejected, 0)

    def test_award_endpoints_swap_both_directions(self):
        image = AWARD.read_bytes()
        central, remote = Central(RUNNER, image), native.Remote(RUNNER, image)
        native.handshake(central, remote)
        # Each receiver allocates its own bits and commits its own detector.
        histories = native.discover(central, remote, showtime=True, clock_symbols=256,
                                    ptm_only=True, guest_loading="both")
        profile = native.phy.g993_2("17a", "998ADE17", us0=False)
        loop = native.g9961.Loop("500 m", [("section", 26, 500)])
        down, up = [native.v.StreamLine(direction, loop, 0, -140, seed, profile)
                    for direction, seed in (("down", 19), ("up", 93))]
        ds, us = range(33, 161), range(870, 998)
        downstream = [(34, 0x80, 12), (47, 0x80, 14)]
        upstream = [(870, 0x199, 12), (886, 0x1b4, 14)]
        with native.clocked(central, histories[0]) as ot, native.clocked(remote, histories[1]) as rt:
            self.assertEqual(native.peek(ot, "X", 0x4060, 2), [5, 5])
            self.assertEqual(native.peek(rt, "X", 0x4061, 2), [5, 5])
            ports = native.PacketPort(), native.PacketPort()
            for port in ports:
                port.ethernet.enabled = True
            clock = native.symbol_clock((ot, rt), profile, ports)
            # Each receive map follows its firmware's own Syncflag detection
            # and bank switch; the bench correlates no Sync symbols.
            dswap = native.FirmwareTxSwap(ot, olr.request_type1(downstream), profile,
                                          slot_driven=True)
            uswap = native.FirmwareTxSwap(rt, olr.request_type1(upstream), profile,
                                          slot_driven=True)
            dbank, ubank = native.GuestRxBank(rt, profile), native.GuestRxBank(ot, profile)
            native.publish_olr_plan(rt, downstream)
            native.publish_feq(ot, up, us)
            native.publish_feq(rt, down, ds)
            paths = (native.payload(down, ot[0], ds, None, *ports, swap=dswap, slots=ot, fft=rt,
                                    rx=dbank),
                     native.payload(up, rt[0], us, None, *reversed(ports), swap=uswap,
                                    slots=rt, fft=ot, rx=ubank))
            wire = [bytearray(), bytearray()]
            eoc = [EocReceiver(), EocReceiver()]
            reads = []  # (first group, RT ACK) for each answered Block Read.
            rt_single = []  # The RT's Single Read ACKs.
            busy = []  # (symbol, RT Y:21 bit 0) at each change.
            retry = None
            for n in range(1, 44000):
                # The RT's request completes at 521. Ask for the upstream
                # swap inside the RT's post-swap measurement window, then
                # again once the window closes.
                if n == 1100:
                    native.publish_olr_plan(ot, upstream)
                state = native.peek(rt, "Y", 0x21)[0] & 1
                if not busy or busy[-1][1] != state:
                    busy.append((n, state))
                if retry is None and n > 1100 and not state:
                    native.publish_olr_plan(ot, upstream)
                    retry = n
                next(clock)
                for side, port in zip(wire, ports):
                    side.extend(port.wire)
                for receiver, port in zip(eoc, ports):
                    receiver.push(port.wire)
                for path in paths:
                    next(path)
                # Pair each RT Block Read ACK with the OT's latest read.
                while eoc[1].frames:
                    message = eoc[1].frames.pop(0)[2]
                    if message[:2] == b"\x81\x84":
                        read = [m for _, _, m in eoc[0].frames if m[:2] == b"\x81\x05"][-1]
                        reads.append((int.from_bytes(read[2:4], "big"), message))
                    if message[:2] == b"\x81\x81":
                        rt_single.append(message)
                if ubank.switches and n > ubank.switches[0] + 2:
                    break
            frames = [olr.request_type1(downstream), olr.request_type1(upstream)]
            # Downstream: the RT's request, the OT's Syncflag at 511 and
            # both endpoints switching at 521.
            self.assertEqual(bytes(wire[1]).count(eoc_frame(frames[0], priority="high")), 1)
            self.assertEqual((dswap.syncflag, dswap.tx_switch, dbank.switches), (511, 521, [521]))
            self.assertEqual(dbank.table, dswap._tx_table)
            # After the switch the RT measures for 96 + 32 + 32 superframes
            # (P:a95e-a9dc, one step per superframe). Y:21 bit 0 marks the
            # window, and the RT defers any OLR request as busy (P:9dd8).
            self.assertEqual(busy, [(1, 0), (775, 1), (42409, 0)])
            self.assertIn(eoc_frame(olr.defer_type1(olr.BUSY), priority="high", response=True),
                          bytes(wire[1]))
            self.assertEqual(native.peek(rt, "X", 0x3aff), [1])
            # Deferred, the OT abandons the request (G.993.2 11.2.3.6) and
            # sends it again when asked. The RT accepts it, transmits the
            # Syncflag and both endpoints switch ten symbols later.
            self.assertEqual(retry, 42409)
            self.assertEqual(bytes(wire[0]).count(eoc_frame(frames[1], priority="high")), 2)
            self.assertEqual((uswap.syncflag, uswap.tx_switch, ubank.switches),
                             (42659, 42669, [42669]))
            self.assertEqual(ubank.table, uswap._tx_table)
            utable, dtable = native.peek(ot, "X", 0x183c, 128), native.peek(rt, "X", 0x18bc, 128)
            self.assertEqual([utable[k - 870] for k in (870, 886)], [0xc199, 0xe1b4])
            self.assertEqual([dtable[k - 33] for k in (34, 47)], [0xc080, 0xe080])
            # The OT sweeps the RT's PMD test parameters (G.993.2 11.2.3.11)
            # in 32-group Block Reads, 0-31 up to 480-511, then group 512.
            # The RT measured SNR from its channel estimate in two-tone
            # groups (X:3b9d) and reports one-tone groups (shift X:3bb1), so
            # reported group g carries measured group g >> 1 if tone g is in
            # the downstream band (P:a37e). It measures neither Hlog nor QLN:
            # those keep their invalid codes.
            self.assertEqual([start for start, _ in reads], list(range(0, 513, 32)))
            measured = 0
            for start, ack in reads:
                count = 1 if start == 512 else 32
                self.assertEqual(len(ack), 2 + 3 * 2 + 4 * count)
                hlog, qln = ack[4:4 + 2 * count], ack[6 + 2 * count:6 + 3 * count]
                self.assertEqual(set(hlog[1::2]) | set(qln), {0xff})
                self.assertEqual(ack[6 + 3 * count:8 + 3 * count], b"\x04\x00")  # 1024 symbols
                for group, value in enumerate(ack[8 + 3 * count:], start):
                    expected = (native.reported_snr(remote.estimate, group >> 1)
                                if group in remote.estimate else 0xff)
                    if expected == 0xff:
                        self.assertEqual(value, 0xff)
                    else:
                        self.assertLessEqual(abs(value - expected), 1, group)
                        measured += 1
            # Reported groups 34-160: tone 33 shares measured group 16 with
            # tone 32, outside the band.
            self.assertEqual(measured, 127)
            # Each side also answers the other's Single Reads (G.993.2
            # Table 11-28): LATN and SATN per band (not measured, 0x3ff),
            # SNRM overall and per band in 0.1 dB (OT US1 6.5 dB, RT DS1
            # 20.9 dB, -51.2 dB elsewhere), ATTNDR 6,611 kbit/s, then
            # near-end and far-end ACTATP in 0.1 dBm: downstream -11.2 dBm,
            # upstream +4.7 dBm, the same on both sides.
            ot_single = [m for _, _, m in eoc[0].frames if m[:2] == b"\x81\x81"]
            unmeasured = "03ff" * 10
            self.assertEqual(set(ot_single), {bytes.fromhex(
                "8181" + unmeasured + "0041fe000041fe00fe00fe00" + "0064e038" + "ff90002f")})
            self.assertEqual(set(rt_single), {bytes.fromhex(
                "8181" + unmeasured + "00d100d1fe00fe00fe00fe00" + "0064e038" + "002fff90")})
            # Each detector saw exactly one flip, and neither firmware logged
            # an error.
            self.assertEqual(native.peek(ot, "X", 0x4095) + native.peek(rt, "X", 0x4096), [0, 0])
            self.assertEqual(native.peek(ot, "X", 0x6d52) + native.peek(rt, "X", 0x6d52), [0, 0])
            self.assertEqual(ports[0].ethernet.rejected + ports[1].ethernet.rejected, 0)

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
