"""Use Metanoia DSP CRC routines at both ends of a framed VDSL2 bench."""
import argparse
from pathlib import Path
import re
import socket
import subprocess

import g9961
import ptm_tc
import vdsl2_link
from .decode import decode


class FirmwareFCS:
    """Run a firmware's 22-word checksum routine in a dedicated DSP process."""

    TIMEOUT = 10

    def __init__(self, runner, package, role):
        memory = decode(package, role)
        entries = [a-2 for a, v in memory.items() if a < 0x400000 and v == 0x8408
                   and memory.get(a-1) == 0x46f400 and memory.get(a-2) == 0x200043]
        self.entry, = entries
        self.call = min(a for a, v in memory.items() if a < 0x400000 and
                        v == 0x0bf080 and memory.get(a+1) == self.entry)
        words = [memory[self.call], memory[self.call+1]]
        words.extend(memory[self.entry+i] for i in range(22))
        self.header = ' '.join(f'{v:x}' for v in [self.call, self.entry, *words])
        self.runner = Path(runner).resolve()
        self.sizes = []
        self.channel = None
        self.proc = None

    def __enter__(self):
        if self.channel is not None:
            raise RuntimeError('metaFcs is already running')
        self.channel, child = socket.socketpair()
        try:
            with child:
                self.proc = subprocess.Popen([self.runner, '--stream'], stdin=child, stdout=child)
            self.channel.settimeout(self.TIMEOUT)
            self.channel.sendall((self.header + '\n').encode('ascii'))
            if self._read(8) != b'READY 1\n':
                raise RuntimeError('invalid metaFcs startup reply')
        except (OSError, RuntimeError) as exc:
            self.close()
            raise RuntimeError(f'could not start {self.runner} in stream mode; rebuild metaFcs') from exc
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if self.channel is not None:
            self.channel.close()
            self.channel = None
        if self.proc is not None:
            try:
                self.proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()

    def _read(self, size):
        reply = bytearray()
        while len(reply) < size:
            chunk = self.channel.recv(size - len(reply))
            if not chunk:
                raise RuntimeError('metaFcs closed the stream before replying')
            reply.extend(chunk)
        return bytes(reply)

    def __call__(self, packet):
        if self.channel is None:
            raise RuntimeError('metaFcs must be used inside a with block')
        packet = bytes(packet)
        if len(packet) > 65535:
            raise ValueError('metaFcs takes at most 65535 bytes per packet')
        try:
            self.channel.sendall(f'{len(packet)} {packet.hex(" ")}\n'.encode('ascii'))
            line = self._read(9)
            if not re.fullmatch(rb'FCS [0-9a-f]{4}\n', line):
                raise RuntimeError(f'invalid metaFcs reply: {line!r}')
        except BaseException:
            self.close()
            raise
        self.sizes.append(len(packet))
        return int(line[4:8], 16)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runner', type=Path)
    parser.add_argument('award', type=Path)
    parser.add_argument('--xenos', type=Path, help='replace Award OT with Xenos OT')
    args = parser.parse_args()
    ot = FirmwareFCS(args.runner, (args.xenos or args.award).read_bytes(), 'ot')
    rt = FirmwareFCS(args.runner, args.award.read_bytes(), 'rt')
    with ot, rt:
        run_link(ot, rt)


def run_link(ot, rt):
    for endpoint in (ot, rt):
        if endpoint(b'123456789') != 0x906e:
            raise RuntimeError('Failed FCS check vector')
        if endpoint(bytes(range(256))) != ptm_tc.fcs(bytes(range(256))):
            raise RuntimeError('FCS differs from the bench over all octet values')
    # A correct exchange alone cannot detect a receiver that ignores the CRC.
    sender = ptm_tc.Transmitter(checksum=ot)
    sender.send(bytes(range(64)))
    damaged = bytearray(sender.take(5 * ptm_tc.CODEWORD))
    damaged[10] ^= 1
    receiver = ptm_tc.Receiver(checksum=rt)
    receiver.push(damaged)
    if receiver.packets or receiver.report.crc_errors != 1:
        raise RuntimeError('Corrupted frame was not rejected')
    loop = g9961.Loop('26 AWG 500 m', [('section', 26, 500)])
    for direction, tx, rx in [('down', ot, rt), ('up', rt, ot)]:
        tx.sizes.clear()
        rx.sizes.clear()
        packets = [bytes((i + n + (direction == 'up')) % 256 for i in range(n))
                   for n in (64, 257, 1518)]
        result = vdsl2_link.run_direction(direction, framed=True, loop=loop,
                                         packets=packets, tx_fcs=tx, rx_fcs=rx)
        print(f'{direction}: P:{tx.entry:06x} -> P:{rx.entry:06x}, '
              f'{len(result.packets)} packets, {result.bit_errors} bit errors, '
              f'{result.ptm.crc_errors} CRC errors')
        if (result.packets != packets or result.bit_errors or result.ptm.crc_errors
                or tx.sizes != rx.sizes or tx.sizes != list(map(len, packets))):
            raise RuntimeError('Link verification failed')


if __name__ == '__main__':
    main()
