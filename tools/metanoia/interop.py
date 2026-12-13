"""Exercise the Python Negotiation state machine against Metanoia over PCM."""
import argparse
from pathlib import Path
from subprocess import CalledProcessError

from ghs import frame, unframe
from ghs_frames import exchange_wire
from ghs_negotiation import DEFAULT_CAPABILITIES, Message, Negotiation, decode_modes
from .handshake import dispatch


def checked_reply(runner, package, role, wire):
    # Send a damaged copy straight to an independent DSP instance. No
    # Python CRC check should be responsible for rejecting this one.
    damaged = bytearray(wire)
    damaged[5] ^= 1
    try:
        dispatch(runner, package, role, wire[3], received=damaged)
    except CalledProcessError as exc:
        if exc.returncode != 9 or 'RX ' not in exc.stdout:
            raise
    else:
        raise RuntimeError('Firmware accepted damaged frame')
    return dispatch(runner, package, role, wire[3], received=wire)


def python_remote(runner, package):
    remote = Negotiation('r', DEFAULT_CAPABILITIES)
    request, = remote.start(0)

    def central(wire):
        if unframe(wire) != request:
            raise RuntimeError('Python CLR changed in transit')
        return checked_reply(runner, package, 'ot', wire)

    cl, _, ms = exchange_wire(frame(request), central, delay=8534, noise=0.075,
                              wire_callbacks=True)
    ack, ms_segment = remote.receive(ms, cl)
    if (decode_modes(ack) != (Message.ACK, {}) or
            decode_modes(ms_segment) != (Message.MS, {}) or remote.selection):
        raise RuntimeError('Unexpected mode selection')
    print(f'Python CLR -> DSP CL -> Python decoded CL at {ms} ms. No common G.dmt mode.')


def python_central(runner, award):
    central = Negotiation('c', DEFAULT_CAPABILITIES)
    central.start(0)
    request = dispatch(runner, award, 'rt', 0x43)

    def reply(wire):
        segment = unframe(wire)
        if segment != unframe(request):
            raise RuntimeError('DSP CLR changed in transit')
        response, = central.receive(0, segment)
        return frame(response)

    def acknowledge(wire):
        if decode_modes(unframe(wire)) != (Message.CL, central.modes):
            raise RuntimeError('Python CL changed in transit')
        ack = checked_reply(runner, award, 'rt', wire)
        if unframe(ack) != bytes([Message.ACK, 3]):
            raise RuntimeError('Unexpected DSP acknowledgement')
        return ack

    _, _, ack, ms = exchange_wire(request, reply, delay=8534, noise=0.075,
                                  followup=acknowledge, wire_callbacks=True)
    central.receive(ms, ack)
    if central.state != 'wait_ms' or central.peer_modes:
        raise RuntimeError('Expected ACK without a common mode')
    print(f'DSP CLR -> Python CL -> DSP ACK received at {ms} ms (revision 3).')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runner', type=Path)
    parser.add_argument('award', type=Path)
    parser.add_argument('--xenos', type=Path)
    args = parser.parse_args()
    package = args.award.read_bytes()
    python_central(args.runner, package)
    python_remote(args.runner, package)
    if args.xenos:
        python_remote(args.runner, args.xenos.read_bytes())
