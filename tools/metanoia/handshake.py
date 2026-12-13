"""Metanoia G.hs transmit dispatch through the Open ADSL PCM receivers."""
import argparse
from pathlib import Path
import subprocess

from ghs import FLAG, unframe
from ghs_frames import exchange_wire
from ghs_negotiation import Message
from .decode import decode


def dispatch(runner, package, role, event, *, received=None):
    memory = decode(package, role)
    if role == 'rt':
        entry = 0x8d11
    else:
        entry = 0x850a if package[0x2a:0x2d] == package[0x2d:0x30] else 0x848a
    command = [Path(runner).resolve(), f'{entry:x}', f'{event:x}']
    if received is not None:
        # No host-supplied message type on the receive path.
        command[2] = '0'
        command.append(received.hex())
    result = subprocess.run(command,
                            input=''.join(f'{a:x} {v:x}\n' for a, v in memory.items()),
                            text=True, capture_output=True, timeout=10, check=True)
    line, = [s for s in result.stdout.splitlines() if s.startswith('TRANSITION ')]
    _, transition, _, steps, _, body = line.split()
    # The DSP queue includes the escaped FCS. Only idle flags are added here.
    wire = bytes([FLAG])*3 + bytes.fromhex(body) + bytes([FLAG])*2
    segment = unframe(wire)
    expected = Message.CLR if role == 'rt' else Message.CL
    target = event << 12 | 0x200 | expected
    revision = 1
    if received is not None and role == 'rt':
        expected, target, revision = Message.ACK, 0x202010, 3
    if int(transition, 16) != target or segment[:2] != bytes([expected, revision]):
        raise RuntimeError(f'Unexpected {role} transition: {line}')
    print(f'{role} P:{entry:06x} transition {transition}, {steps} steps, '
          f'{expected.name} body {body}')
    return wire


def exchange(runner, award, xenos=None):
    remote = dispatch(runner, award, 'rt', 0x43)
    responses = []

    def reply(wire):
        segment = unframe(wire)
        if segment != unframe(remote):
            raise RuntimeError('CLR changed in transit')
        central = dispatch(runner, award if xenos is None else xenos, 'ot', segment[0], received=wire)
        responses.append(unframe(central))
        return central

    cl, clr, ms = exchange_wire(remote, reply, delay=8534, noise=0.075, wire_callbacks=True)
    if responses != [cl] or clr != unframe(remote):
        raise RuntimeError('PCM receiver output mismatch')
    print(f'CLR and CL received byte-exact with valid FCS in {ms} ms of simulated time')
    return cl, clr


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runner', type=Path)
    parser.add_argument('award', type=Path)
    parser.add_argument('--xenos', type=Path)
    args = parser.parse_args()
    exchange(args.runner, args.award.read_bytes(), args.xenos.read_bytes() if args.xenos else None)
