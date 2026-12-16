"""Bounded DSP reset traces using the local patched metaTrace build."""
import hashlib
from pathlib import Path
import subprocess
import unittest

from tools.metanoia.decode import decode

ROOT = Path(__file__).parent / 'specs/pdfs/dsl-co'
RUNNER = ROOT / 'metanoia-local/metaTrace'
AWARD = ROOT / 'metanoia-local/award.b'
XENOS = ROOT / 'public-archives/planet-xenos-v1416c4-firmware_package.b'
DRAYTEK = ROOT.parent / 'dsl-cpe/local/draytek-metanoia/firmware_package.b'


@unittest.skipUnless(RUNNER.is_file(), 'local metaTrace with interpreter bus patch required')
class BootTraceTests(unittest.TestCase):
    def trace(self, memory, *flags, steps=600, status=6):
        data = ''.join(f'{addr:06x} {value:06x}\n' for addr, value in sorted(memory.items()))
        result = subprocess.run([RUNNER, '--boot', str(steps), *flags], input=data,
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, status, (result.stdout[-1000:], result.stderr))
        return [line for line in result.stdout.splitlines()
                if line.startswith(('BUS ', 'PROBE ', 'IO ', 'STOP ', 'TRANSFER ', 'READY-PROBE ',
                                    'PACKED ', 'FFFD ', 'COUNT-PROBE ', 'TABLE ',
                                    'UPLOAD ', 'UPLOAD-PROBE ', 'FFF8 ', 'Y-PORT ',
                                    'Y-PORT-DONE ', 'FFF0-CLEAR ', 'FFF0-MEM ', 'Y-COMMAND ', 'Y-START ', 'Y-READY ', 'Y-STREAM ', 'Y-STREAM-DONE ', 'Y-FOLLOW ', 'Y-RECONFIG ', 'Y-RX-ARM ', 'Y-RX-READY ', 'AWARD-DISPATCH ', 'LINE-IRQ ', 'LINE-IRQ-ENTER ',
                                    'LINE-IRQ-RETURN ', 'LINE-REG ', 'LINE-DMA-POST ',
                                    'RX-COUNT ', 'RX-TOTALS ', 'RX-LINE-COUNT ', 'RX-CALLBACK ',
                                    'ACTIVATION-TICK ', 'ACTIVATION-WAIT '))]

    def test_external_read_modify_write_and_unknown_address(self):
        # Initialize an X latch, BSET bit 18, then attempt an unmapped X write.
        words = [0x44f400, 0x123456, 0x447000, 0xfff70d,
                 0x0a7032, 0xfff70d, 0x447000, 0xfff800]
        self.assertEqual(self.trace(dict(enumerate(words))), [
            'BUS step=2 pc=000002 W X:fff70d = 123456',
            'BUS step=3 pc=000004 R X:fff70d = 123456',
            'BUS step=3 pc=000004 W X:fff70d = 163456',
            'STOP step=4 pc=000006 unsupported external W X:fff800 = 123456',
        ])

    def test_unsupported_access_reports_inner_pc(self):
        # DO #8 containing a store and a spin; stopping must unwind the DO.
        # The REP case likewise reports the repeated opcode, not the prefix.
        for prefix, pc in [([0x060880, 6], 4), ([0x0608a0], 3)]:
            with self.subTest(pc=pc):
                words = [0x44f400, 0x123456, *prefix, 0x447000, 0xfff800, 0x0c0006]
                self.assertEqual(self.trace(dict(enumerate(words))), [
                    f'STOP step=2 pc={pc:06x} unsupported external W X:fff800 = 123456',
                ])

    def test_y_probe_does_not_acknowledge_reads_nonzero_writes_or_holes(self):
        for op, addr, value, report in [
            (0x4cf000, 0xfffb01, 0, 'R Y:fffb01'),
            (0x4c7000, 0xfffb01, 1, 'W Y:fffb01 = 000001'),
            (0x4c7000, 0xfffb0e, 0, 'W Y:fffb0e = 000000'),
            (0x4cf000, 0xfffc01, 0, 'R Y:fffc01'),
            (0x4c7000, 0xfffc01, 1, 'W Y:fffc01 = 000001'),
            (0x4c7000, 0xfffc10, 0, 'W Y:fffc10 = 000000'),
        ]:
            with self.subTest(report=report):
                words = [0x44f400, value, op, addr]
                self.assertEqual(self.trace(dict(enumerate(words)), '--probe-y-zero=both'), [
                    f'STOP step=2 pc=000002 unsupported external {report}',
                ])

    def check_image(self, package, role, first, second):
        memory = decode(package.read_bytes(), role)
        events = self.trace(memory)
        self.assertEqual(events[-1], f'STOP {first} unsupported external W Y:fffb01 = 000000')
        self.assertTrue(any(line.endswith('W X:fff70d = 040000') for line in events))
        self.assertTrue(any(line.endswith('W X:fff70d = 000204') for line in events))
        events = self.trace(memory, '--probe-y-zero')
        self.assertEqual(sum(line.startswith('PROBE ') for line in events), 43)
        self.assertEqual(events[-1], f'STOP {second} unsupported external W Y:fffc01 = 000000')
        return memory

    def check_both_blocks(self, memory, *probes, status=6):
        events = self.trace(memory, '--probe-y-zero=both', *probes, steps=6000, status=status)
        self.assertEqual(sum(line.startswith('PROBE ') for line in events), 43 + 62)
        return events

    def check_transfer(self, events, role_flag, frontier):
        addresses = [*range(0xfffa06, 0xfffa0d), *range(0xfffa0f, 0xfffa20)]
        values = [0x4b7008, 0, 0, 0, role_flag, 0x4b0, 0x1002, *([0] * 16), 3]
        self.assertEqual([line.split(' W ')[1] for line in events if line.startswith('TRANSFER ')],
                         [f'Y:{addr:06x} = {value:06x}' for addr, value in zip(addresses, values)])
        self.assertEqual(events[-1], frontier)

    def check_fffd(self, memory, role, step, read_pc, frontier_pc, *probes):
        flags = ('--probe-transfer', '--probe-packed', *probes)
        events = self.check_both_blocks(memory, *flags)
        packed = ([0x009011, 0x019000, 0, 0, 0] if role == 'rt'
                  else [0x028038, 0x040048, 0x058060, 0x10117f, 0x1ff000])
        self.assertEqual([line.split(' W ')[1] for line in events if line.startswith('PACKED ')],
                         [f'Y:{0xfffa00+i:06x} = {value:06x} (hi={value>>12:03x} lo={value&0xfff:03x})'
                          for i, value in enumerate(packed)])
        self.assertTrue(events[-1].endswith('unsupported external W Y:fffd00 = 000000'))

        flags += ('--probe-fffd',)
        events = self.check_both_blocks(memory, *flags)
        offsets = [0, 2, 4, 5, 6, 7, 9, 8, 0x10, 0x11, 0x14, 0x15, 0x16, 0x17, 0x18]
        values = [0, 0x28a4, 0, 0x3800, 0x2000, 0, 0x2000, 0x1000,
                  0x3800, 0x3800, 0x6874, 0x2000, 0x4800, 0, 0x1ce0]
        writes = [line.split(' W ')[1] for line in events if line.startswith('FFFD ')]
        self.assertEqual(writes, [f'Y:{0xfffd00+i:06x} = {value:06x}' for i, value in zip(offsets, values)]
                         + ['Y:ffffc5 = 100000 (stub)', 'Y:ffffc5 = 103800 (stub)'])
        self.assertEqual(events[-1], f'STOP step={step} pc={read_pc:06x} unsupported external R Y:fffd17')

        for count, steps, table in [(2, 275, '620100 000001'), (4, 537, 'ca6200 170100 000017 000001')]:
            with self.subTest(count=count):
                events = self.check_both_blocks(memory, *flags, f'--probe-fffd-count={count}')
                self.assertEqual(events[-4:], [
                    f'COUNT-PROBE step={step} pc={read_pc:06x} R Y:fffd17 = {count:06x} (one-shot)',
                    'TABLE before X:000200' + ' 000000' * (count + 1),
                    f'STOP step={step+steps} pc={read_pc+3:06x} unsupported external R Y:fffd17',
                    f'TABLE after X:000200 {table} 000000',
                ])

        for second_count in (2, 3, 4):
            with self.subTest(second_count=second_count):
                events = self.check_both_blocks(memory, *flags, '--probe-fffd-count=4',
                                                f'--probe-fffd-upload-count={second_count}')
                self.assertEqual([line for line in events if line.startswith('UPLOAD-PROBE ')], [
                    f'UPLOAD-PROBE step={step+537} pc={read_pc+3:06x} R Y:fffd17 = {second_count:06x} (one-shot)',
                ])
                uploaded = ['ca6200', '170100'][:second_count // 2]
                self.assertEqual([line.split(' W ')[1] for line in events if line.startswith('UPLOAD ')],
                                 ['Y:ffffc5 = 110000 (stub)']
                                 + [f'Y:ffffc4 = {word} (stub)' for word in uploaded]
                                 + ['Y:ffffc7 = 400008 (stub)'])
                self.assertEqual(events[-2:], [
                    f'STOP step={step+568} pc={frontier_pc:06x} unsupported external W Y:fff800 = 02f699',
                    'TABLE after X:000200 ca6200 170100 000017 000001 000000',
                ])

    fff8_flags = ('--probe-transfer', '--probe-packed', '--probe-fffd', '--probe-fffd-count=4',
                  '--probe-fffd-upload-count=3', '--probe-fff8')

    def check_fff8(self, memory, role, *probes):
        flags = self.fff8_flags + probes
        step, clear_pc, overlay_pc = {
            'ot': (4941, 0x815d, 0x8173), 'rt': (5261, 0x89d5, 0x89eb), 'xenos': (4156, 0x81ea, 0x8200),
        }[role]
        events = self.check_both_blocks(memory, *flags)
        fff8 = [line.split(' pc=')[1].split(' ', 1)[1] for line in events if line.startswith('FFF8 ')]
        self.assertEqual(len(fff8), 62)
        self.assertEqual(fff8[0], 'W Y:fff800 = 02f699')
        self.assertEqual([op for op in fff8 if 'Y:fff828' in op], [
            'W Y:fff828 = 22a258', 'R Y:fff828 = 22a258 (latch)', 'W Y:fff828 = 22a258',
        ])
        self.assertEqual([op for op in fff8 if 'Y:fff81d' in op], [
            f'W Y:fff81d = {"d6bf00" if role == "rt" else "aa9f00"}',
        ])
        self.assertEqual([line.split(' W ')[1] for line in events if ' W Y:fffffd' in line], [
            'Y:fffffd = 102000 (stub)', 'Y:fffffd = 1024b0 (stub)',
        ])
        word = '5aaa00' if role == 'rt' else '800c00'
        self.assertEqual([line for line in events if line.startswith('Y-PORT-DONE ')], [
            'Y-PORT-DONE words=1200 first=800300 last=800300 changes=0',
            f'Y-PORT-DONE words=2 first={word} last={word} changes=0',
        ])
        self.assertEqual(events[-2], f'STOP step={step} pc={clear_pc:06x} unsupported external W Y:fff000 = 000000')
        events = self.check_both_blocks(memory, *flags, '--probe-fff0-clear')
        self.assertEqual(events[-3:-1], [
            f'FFF0-CLEAR step={step} pc={clear_pc:06x} Y:fff000-fff6ff words=1792',
            f'STOP step={step+15} pc={overlay_pc:06x} unsupported external W Y:fff620 = 200000',
        ])

    @unittest.skipUnless(AWARD.is_file(), 'local Award image required')
    def test_fff0_clear_rejects_nonzero_writes(self):
        memory = decode(AWARD.read_bytes(), 'ot')
        self.assertEqual(memory[0x8158], 0x240000)  # move #0,x0
        memory[0x8158] = 0x240100  # Short fractional immediate 1 loads 0x010000.
        events = self.check_both_blocks(memory, *self.fff8_flags, '--probe-fff0-clear')
        self.assertEqual(events[-2], 'STOP step=4941 pc=00815d unsupported external W Y:fff000 = 010000')
        self.assertFalse(any(line.startswith('FFF0-CLEAR ') for line in events))

    @unittest.skipUnless(AWARD.is_file(), 'local Award image required')
    def test_award_reaches_board_ready_poll_from_reset(self):
        flags = (*self.fff8_flags, '--probe-fff0-clear', '--probe-fff0-memory')
        for role, xstep, xpc, ystep, ypc, pollpc in (
            ('ot', 4999, 0x1593, 5131, 0x3201, 0x3206),
            ('rt', 5319, 0x154a, 5451, 0x325e, 0x3263),
        ):
            with self.subTest(role=role):
                memory = decode(AWARD.read_bytes(), role)
                events = self.check_both_blocks(memory, *flags)
                self.assertIn(f'STOP step={xstep} pc={xpc:06x} unsupported external W X:fff800 = 000001', events)
                stores = [e.split(' W ')[1] for e in events if e.startswith('FFF0-MEM ')]
                self.assertEqual(stores, [
                    'Y:fff620 = 200000', 'Y:fff660 = 200000', 'Y:fff6a0 = 200100',
                    'Y:fff480 = 200100', 'Y:fff520 = 200000', 'Y:fff5a0 = 200000',
                ])
                events = self.check_both_blocks(memory, *flags, '--probe-x-control')
                self.assertIn(f'STOP step={ystep} pc={ypc:06x} unsupported external W Y:fff904 = 000013', events)
                events = self.check_both_blocks(memory, *flags, '--probe-x-control',
                                                '--probe-y-command', status=4)
                self.assertIn(f'STOP step={ystep+4} pc={pollpc:06x} self-loop', events)

    @unittest.skipUnless(AWARD.is_file(), 'local Award image required')
    def test_award_completion_requires_start_bit(self):
        flags = (*self.fff8_flags, '--probe-fff0-clear', '--probe-fff0-memory',
                 '--probe-x-control', '--probe-y-command', '--probe-y-ready')
        for role, start, poll, stop_step, stop_pc in (
            ('ot', 0x3203, 0x3206, 5388, 0x18e7),
            ('rt', 0x3260, 0x3263, 5708, 0x189e),
        ):
            with self.subTest(role=role):
                memory = decode(AWARD.read_bytes(), role)
                events = self.check_both_blocks(memory, *flags)
                starts = [e for e in events if e.startswith('Y-START ')]
                ready = [e for e in events if e.startswith('Y-READY ')]
                self.assertEqual(len(starts), 1)
                self.assertEqual(len(ready), 1)
                self.assertEqual(int(ready[0].split()[1][5:]) - int(starts[0].split()[1][5:]), 8)
                self.assertIn(f'pc={poll:06x} R Y:ffffce = 800000', ready[0])
                self.assertIn('Y-STREAM-DONE words=320 first=000000 last=000000 nonzero=108', events)
                self.assertIn(f'STOP step={stop_step} pc={stop_pc:06x} unsupported external W Y:fffc02 = 008a0a', events)
                self.assertEqual(memory[start], 0x0a8f61)  # BSET #1,Y:ffffcf
                memory[start] = 0x0a8f60  # BSET #0: no start transition.
                events = self.check_both_blocks(memory, *flags, status=4)
                self.assertFalse(any(e.startswith(('Y-START ', 'Y-READY ')) for e in events))
                self.assertTrue(events[-1].endswith(f'pc={poll:06x} self-loop'))

    @unittest.skipUnless(AWARD.is_file(), 'local Award image required')
    def test_award_reconfigure_records_full_stream_and_preserves_line_wait(self):
        flags = (*self.fff8_flags[:-2], '--probe-fffd-upload-count=4', '--probe-fff8',
                 '--probe-fff0-clear', '--probe-fff0-memory', '--probe-x-control',
                 '--probe-y-command', '--probe-y-ready', '--probe-y-reconfigure')
        expected = ['fffc02 = 008a0a', 'fffc03 = 00bbaa', 'fffc04 = 00812c',
                    'fffc06 = 000095', 'fffc08 = 00012c', 'fffc1a = 000095',
                    'fffc0a = 000000', 'fffc0c = 000000', 'fffc0e = 000000', 'fffc01 = 12e12e']
        for role, config_pc, poll_pc, stream_pc in (
            ('ot', 0x18e7, 0x6373, 0x3219), ('rt', 0x189e, 0x6873, 0x3276),
        ):
            with self.subTest(role=role):
                memory = decode(AWARD.read_bytes(), role)
                events = self.check_both_blocks(memory, *flags, status=10)
                stream = [line for line in events if line.startswith('Y-STREAM ')]
                self.assertEqual(len(stream), 320)
                for i, line in enumerate(stream):
                    self.assertIn(f'pc={stream_pc+i%2:06x} word={i+1} ', line)
                words = b''.join(bytes.fromhex(line.rsplit('=', 1)[1]) for line in stream)
                self.assertEqual(hashlib.sha256(words).hexdigest(), 'b95477a3c868bc3620c30befd96cc14d22a6adb36cf7c6ebdcbe09b942b18d45')
                self.assertEqual([line.split(' W Y:')[1].split(' (')[0] for line in events
                                  if line.startswith('Y-RECONFIG ')], expected)
                self.assertTrue(events[-1].endswith(f'pc={poll_pc:06x} polling Y:ffffee bit 23 (stub reads zero)'))

                # An incorrect config word is neither stored nor acknowledged.
                memory[config_pc - 1] = 0x008a0b
                events = self.check_both_blocks(memory, *flags)
                self.assertFalse(any(line.startswith('Y-RECONFIG ') for line in events))
                self.assertIn('unsupported external W Y:fffc02 = 008a0b', events[-2])

    @unittest.skipUnless(AWARD.is_file(), 'local Award image required')
    def test_award_receive_probe_reaches_dispatcher_only_after_guest_arm(self):
        flags = ('--probe-y-zero=both', *self.fff8_flags[:-2], '--probe-fffd-upload-count=4',
                 '--probe-fff8', '--probe-fff0-clear', '--probe-fff0-memory', '--probe-x-control',
                 '--probe-y-command', '--probe-y-ready', '--probe-y-reconfigure', '--probe-y-rx-event')
        package = AWARD.read_bytes()
        for role, enable, arm, poll, dispatch, arm_step, dispatch_step in (
            ('ot', 0x1c41, 0x1c71, 0x6373, 0x6238, 5479, 5694),
            ('rt', 0x1bf8, 0x1c28, 0x6873, 0x6734, 5799, 6033),
        ):
            with self.subTest(role=role):
                memory = decode(package, role)
                events = self.trace(memory, *flags, steps=10000, status=5)
                arm_events = [e for e in events if e.startswith('Y-RX-ARM ')]
                self.assertEqual(arm_events, [
                    f'Y-RX-ARM step={arm_step} pc={arm:06x} W Y:fffff6 = 040000 (event at step {arm_step+48})',
                ])
                ready = [e for e in events if e.startswith('Y-RX-READY ')]
                self.assertEqual(ready, [
                    f'Y-RX-READY step={arm_step+48} pc={poll:06x} R Y:ffffee = 800000 (synthetic receive event)',
                ])
                entry = [e for e in events if e.startswith('AWARD-DISPATCH ')]
                self.assertEqual(len(entry), 1)
                self.assertIn(f'step={dispatch_step} pc={dispatch:06x} entry={dispatch+2:06x}', entry[0])
                self.assertTrue(events[-1].endswith('dispatch budget'))
                self.assertEqual(memory[enable], 0x0aaf61)
                self.assertEqual(memory[enable+1], 0x0ab76b)
                self.assertEqual(memory[arm+1], 0x040000)
                for addr, value in ((enable, 0x0aaf60), (enable+1, 0x0ab76a), (arm+1, 0x020000)):
                    with self.subTest(disabled=hex(addr)):
                        events = self.trace({**memory, addr: value}, *flags, steps=10000, status=10)
                        self.assertFalse(any(e.startswith(('Y-RX-', 'AWARD-DISPATCH ')) for e in events))
                        self.assertIn(f'pc={poll:06x} polling Y:ffffee bit 23', events[-1])

    @unittest.skipUnless(AWARD.is_file(), 'local Award image required')
    def test_first_symbol_interrupts_expose_two_distinct_cold_boot_blockers(self):
        flags = ('--probe-y-zero=both', *self.fff8_flags[:-2], '--probe-fffd-upload-count=4',
                 '--probe-fff8', '--probe-fff0-clear', '--probe-fff0-memory', '--probe-x-control',
                 '--probe-y-command', '--probe-y-ready', '--probe-y-reconfigure', '--probe-y-rx-event',
                 '--probe-first-symbol')
        package = AWARD.read_bytes()
        for role, tx_pc, rx_pc, initial in (
            ('ot', 0x443f, 0x1092, 0), ('rt', 0x4164, 0x1049, 1),
        ):
            with self.subTest(role=role):
                memory = decode(package, role)
                events = self.trace(memory, *flags, steps=7000)
                self.assertIn(f'pc={tx_pc:06x} unsupported external R Y:fffa0a', events[-2])
                self.assertEqual(sum(e.startswith('LINE-IRQ-ENTER ') for e in events), 1)
                self.assertFalse(any(e.startswith('LINE-IRQ-RETURN ') for e in events))

                events = self.trace(memory, *flags, '--probe-symbol-latches', steps=7000, status=5)
                regs = [e for e in events if e.startswith('LINE-REG ')]
                self.assertEqual(len(regs), 5)
                self.assertTrue(regs[0].endswith(f'R Y:fffa0a = {initial:06x} (latch)'))
                returns = [e.split(' vector=')[1] for e in events if e.startswith('LINE-IRQ-RETURN ')]
                self.assertEqual(returns, ['36 Y:003ee9=000000 Y:000018=800000',
                                           '18 Y:003ee9=000000 Y:000018=800000'])

                events = self.trace(memory, *flags, '--probe-symbol-latches', '--probe-rx-mailbox', steps=7000)
                self.assertEqual(sum(e.startswith('LINE-DMA-POST ') for e in events), 1)
                self.assertIn(f'pc={rx_pc:06x} unsupported external R X:fff863', events[-2])
                self.assertEqual(sum(e.startswith('LINE-IRQ-RETURN ') for e in events), 1)

    @unittest.skipUnless(AWARD.is_file(), 'local Award image required')
    def test_cold_rx_consumes_counter_snapshots_without_arming_training(self):
        flags = ('--probe-y-zero=both', *self.fff8_flags[:-2], '--probe-fffd-upload-count=4',
                 '--probe-fff8', '--probe-fff0-clear', '--probe-fff0-memory', '--probe-x-control',
                 '--probe-y-command', '--probe-y-ready', '--probe-y-reconfigure', '--probe-y-rx-event',
                 '--probe-first-symbol', '--probe-symbol-latches', '--probe-rx-mailbox')
        package = AWARD.read_bytes()
        for role, pc, active, idle, count, service in (
            ('ot', 0x133f, 'OT', 0x3c3, 8, 0x643b), ('rt', 0x12f6, 'RT', 0x3c5, 9, 0x694d),
        ):
            with self.subTest(role=role):
                memory = decode(package, role)
                for fixture, offset in (('low', 0), ('high', 64)):
                    events = self.trace(memory, *flags, f'--probe-rx-counters={fixture}', steps=8000)
                    reads = [e.split(' X:')[1] for e in events if e.startswith('RX-COUNT ')]
                    addresses = (0xfff863, 0xfff864, *range(0xfff84c, 0xfff850))
                    self.assertEqual(reads, [
                        f'{addr:06x} = {value+offset:06x} prior=000000 (fixture)'
                        for addr, value in zip(addresses, (1, 63, 0, 2, 3, 4))
                    ])
                    totals = [e for e in events if e.startswith('RX-TOTALS ')]
                    self.assertEqual(len(totals), 1)
                    self.assertIn(f'{active}=000040,000009', totals[0])
                    self.assertIn(f'pc={pc:06x} unsupported external R Y:fffc30', events[-2])

                events = self.trace(memory, *flags, '--probe-rx-counters=low',
                                    '--probe-rx-line-counters', steps=8000, status=5)
                self.assertEqual([e.split(' Y:')[1] for e in events if e.startswith('RX-LINE-COUNT ')],
                                 ['fffc30 = 000007 (fixture)', 'fffc31 = 00000b (fixture)'])
                callbacks = [e for e in events if e.startswith('RX-CALLBACK ')]
                self.assertEqual(len(callbacks), count + 1)
                self.assertTrue(all(e.endswith(f'target={idle:06x} entry=00000c') for e in callbacks[:-1]))
                self.assertTrue(callbacks[-1].endswith(f'target={service:06x} entry=0bf080'))
                self.assertTrue(any(e.endswith('vector=18 Y:003ee9=000000 Y:000018=800000')
                                    for e in events if e.startswith('LINE-IRQ-RETURN ')))

    @unittest.skipUnless(AWARD.is_file(), 'local Award image required')
    def test_cold_activation_clock_reaches_guest_start_gate(self):
        flags = ('--probe-y-zero=both', *self.fff8_flags[:-2], '--probe-fffd-upload-count=4',
                 '--probe-fff8', '--probe-fff0-clear', '--probe-fff0-memory', '--probe-x-control',
                 '--probe-y-command', '--probe-y-ready', '--probe-y-reconfigure', '--probe-y-rx-event',
                 '--probe-first-symbol', '--probe-symbol-latches', '--probe-rx-mailbox',
                 '--probe-rx-counters=low', '--probe-rx-line-counters', '--probe-activation-clock')
        for package, role, milestones, gate in (
            (AWARD, 'ot', ['tick=250 X:20=000000 X:21=000a74 X:22=000a81 X:2a=003aa1',
                    'tick=1175 X:20=000000 X:21=0003c3 X:22=003158 X:2a=003aa3',
                    'tick=1300 X:20=000000 X:21=0003c3 X:22=003158 X:2a=003aa3'],
             'tick=1176 pc=00315a X:003c1c=000000 missing bit 1'),
            (AWARD, 'rt', ['tick=251 X:20=000000 X:21=000a7e X:22=000a8b X:2a=003ed6',
                    'tick=1176 X:20=000000 X:21=0003c5 X:22=0031b5 X:2a=003ed8',
                    'tick=1300 X:20=000000 X:21=0003c5 X:22=0031b5 X:2a=003ed8'],
             'tick=1177 pc=0031b7 X:003c19=000000 missing bit 1'),
            (DRAYTEK, 'ot', ['tick=1175 X:20=000000 X:21=0003c3 X:22=003151 X:2a=003a9c'],
             'tick=1176 pc=003153 X:003c1c=000000 missing bit 1'),
            (DRAYTEK, 'rt', ['tick=1176 X:20=000000 X:21=0003c5 X:22=0031ae X:2a=003ed1'],
             'tick=1177 pc=0031b0 X:003c19=000000 missing bit 1'),
        ):
            if not package.is_file():
                continue
            with self.subTest(package=package.name, role=role):
                events = self.trace(decode(package.read_bytes(), role), *flags, steps=1000000, status=5)
                for milestone in milestones:
                    self.assertIn('ACTIVATION-TICK '+milestone, events)
                self.assertIn('ACTIVATION-WAIT '+gate, events)
                self.assertEqual(sum(e.startswith('LINE-IRQ-RETURN ') and 'vector=18' in e
                                     for e in events), 1300)

    def test_upload_probe_rejects_counts_outside_the_generated_table(self):
        for second_count in (0, 1, 5):
            with self.subTest(second_count=second_count):
                result = subprocess.run([RUNNER, '--boot', '600', '--probe-y-zero=both', '--probe-transfer',
                                         '--probe-packed', '--probe-fffd', '--probe-fffd-count=4',
                                         f'--probe-fffd-upload-count={second_count}'],
                                        input='', text=True, capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 1)
                self.assertIn('usage: metaTrace', result.stderr)

    def test_count_probe_does_not_supply_a_value_before_setup(self):
        memory = {0: 0x4cf000, 1: 0xfffd17}  # move Y:fffd17,x0
        self.assertEqual(self.trace(memory, '--probe-y-zero=both', '--probe-transfer', '--probe-packed',
                                    '--probe-fffd', '--probe-fffd-count=4'), [
            'STOP step=1 pc=000000 unsupported external R Y:fffd17',
        ])

    def test_transfer_probe_rejects_out_of_order_duplicate_and_read(self):
        for ops, last in [
            ([0x4c7000, 0xfffa07], 'pc=000002 unsupported external W Y:fffa07 = 123456'),
            ([0x4cf000, 0xfffa06], 'pc=000002 unsupported external R Y:fffa06'),
            ([0x4c7000, 0xfffa06, 0x4c7000, 0xfffa06],
             'pc=000004 unsupported external W Y:fffa06 = 123456'),
        ]:
            with self.subTest(last=last):
                words = [0x44f400, 0x123456, *ops]
                events = self.trace(dict(enumerate(words)), '--probe-y-zero=both', '--probe-transfer')
                self.assertTrue(events[-1].endswith(last), events)
                self.assertEqual(sum(line.startswith('TRANSFER ') for line in events), int(len(ops) == 4))

    @unittest.skipUnless(AWARD.is_file(), 'local Award image required')
    def test_award_ot_and_rt(self):
        for role, first, second, third, fourth, step, read_pc, frontier_pc in (
            ('ot', 'step=331 pc=001df0', 'step=383 pc=001e54', 'step=3859 pc=0042cf',
             'step=4041 pc=004393 unsupported external W Y:fffa00 = 028038', 4093, 0x5950, 0x5b63),
            ('rt', 'step=329 pc=001da7', 'step=381 pc=001e0b', 'step=4209 pc=003ff4',
             'step=4357 pc=0040b8 unsupported external W Y:fffa00 = 009011', 4409, 0x4231, 0x449a),
        ):
            with self.subTest(role=role):
                memory = self.check_image(AWARD, role, first, second)
                events = self.check_both_blocks(memory)
                self.assertEqual(events[-1], f'STOP {third} unsupported external W Y:fffa06 = 4b7008')
                self.check_transfer(self.check_both_blocks(memory, '--probe-transfer'),
                                    int(role == 'rt'), f'STOP {fourth}')
                self.check_fffd(memory, role, step, read_pc, frontier_pc)
                self.check_fff8(memory, role)

    @unittest.skipUnless(XENOS.is_file(), 'local Xenos image required')
    def test_xenos_ot(self):
        memory = self.check_image(XENOS, 'ot', 'step=331 pc=001e18', 'step=383 pc=001e7c')
        events = self.check_both_blocks(memory, status=8)
        self.assertEqual(events[-5:], [
            'IO step=534 pc=000a97 W X:ffffba = 000700 (stub)',
            'IO step=537 pc=000a9b R X:ffffbb = 000000 (stub)',
            'IO step=540 pc=000a9b R X:ffffbb = 000000 (stub)',
            'IO step=543 pc=000a9b R X:ffffbb = 000000 (stub)',
            'STOP step=543 pc=000a9b polling X:ffffbb bit 4 (stub reads zero)',
        ])
        events = self.check_both_blocks(memory, '--probe-xenos-ready-once', status=9)
        self.assertEqual(events[-3:], [
            'READY-PROBE step=543 pc=000a9b R X:ffffbb = 000010 (one-shot)',
            'IO step=645 pc=000a97 W X:ffffba = 200b00 (stub)',
            'STOP step=648 pc=000a9b unsupported on-chip R X:ffffbb after ready pulse',
        ])
        events = self.check_both_blocks(memory, '--probe-xenos-ready-table')
        words = [line.split(' = ')[1].split()[0] for line in events if 'pc=000a97 W X:ffffba' in line]
        self.assertEqual(words, [f'{memory[0x802324 + i * 2]:06x}' for i in range(12)])
        self.assertEqual(sum(line.startswith('READY-PROBE ') for line in events), 12)
        self.assertEqual(events[-1], 'STOP step=3074 pc=0044d0 unsupported external W Y:fffa06 = 4b7008')
        altered = dict(memory)
        altered[0x802326] ^= 0x100  # Do not acknowledge a different second command.
        rejected = self.check_both_blocks(altered, '--probe-xenos-ready-table', status=9)
        self.assertEqual(sum(line.startswith('READY-PROBE ') for line in rejected), 1)
        self.assertEqual(rejected[-1], 'STOP step=648 pc=000a9b unsupported on-chip R X:ffffbb after ready pulse')
        events = self.check_both_blocks(memory, '--probe-xenos-ready-table', '--probe-transfer')
        self.check_transfer(events, 0, 'STOP step=3256 pc=004594 unsupported external W Y:fffa00 = 028038')
        self.check_fffd(memory, 'ot', 3308, 0x5b00, 0x5ca0, '--probe-xenos-ready-table')
        self.check_fff8(memory, 'xenos', '--probe-xenos-ready-table')
