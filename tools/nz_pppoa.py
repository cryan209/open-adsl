"""Telecom NZ VC-MUX PPPoA over the PTC 273 ADSL2+ framing experiment.

Assumes an open PPP session. No TCP state machine: ACK ratios only constrain
steady-state cell budgets. The separate burst test replays actual data PDUs.
"""
import argparse
from itertools import zip_longest
import struct

import aal5
import adsl2plus_link as link
import atm
import g9961
import pmstc
from tools import nz_adsl

NZ = (0, 100)
BRIDGE = (0, 110)
OVERSEAS = (8, 35)
IPV4 = b'\x00\x21'


def checksum(data):
    data += bytes(len(data) % 2)
    total = sum(v for (v,) in struct.iter_unpack('!H', data))
    while total >> 16:
        total = (total & 65535) + (total >> 16)
    return total ^ 65535


def packet(size, index=0, *, reverse=False):
    """RFC 2364 section 5, two-octet PPP protocol, IPv4 and TCP without options."""
    if not 40 <= size <= 1500:
        raise ValueError('expected 40..1500 IPv4 bytes')
    src, dst = bytes((192, 0, 2, 1)), bytes((198, 51, 100, 2))
    ports = (443, 50000)
    if reverse:
        src, dst = dst, src
        ports = ports[::-1]
    payload = bytes([index % 256]) * (size-40)
    ip = struct.pack('!BBHHHBBH4s4s', 0x45, 0, size, index, 0, 64, 6, 0, src, dst)
    ip = ip[:10] + checksum(ip).to_bytes(2, 'big') + ip[12:]
    tcp = struct.pack('!HHIIHHHH', *ports, 1+index*len(payload), 1, 0x5010, 65535, 0, 0)
    pseudo = src + dst + struct.pack('!BBH', 0, 6, size-20)
    check = checksum(pseudo + tcp + payload)
    return IPV4 + ip + tcp[:16] + check.to_bytes(2, 'big') + tcp[18:] + payload


def bridged(pdu):
    """RFC 2684 section 5.2, no LAN FCS, best-effort VLAN 10, PPPoE session 1."""
    if not pdu.startswith(IPV4) or not 40 <= len(pdu)-2 <= 1492:
        raise ValueError('expected PPP IPv4, at most 1492 IP bytes')
    snap = bytes.fromhex('aa aa 03 00 80 c2 00 07 00 00')
    mac = bytes.fromhex('02 00 00 00 00 01 02 00 00 00 00 02')
    tag = struct.pack('!HHH', 0x8100, 10, 0x8864)
    return snap + mac + tag + struct.pack('!BBHH', 0x11, 0, 1, len(pdu)) + pdu


def cells(size):
    return sum(1 for _ in aal5.segment(packet(size), vpi=NZ[0], vci=NZ[1]))


def ceiling(down, up, size, ack_every):
    """TCP payload bit/s limited by either data cells or reverse ACK cells."""
    if size <= 40 or ack_every < 1:
        raise ValueError('expected data payload and positive ACK interval')
    return min(down / cells(size), up * ack_every / cells(40)) * (size-40) / atm.CELL


def replay(config, size=1500, count=8, *, dual=False):
    """Compare PVC filters after a single shared bearer, alternating cells for dual PVCs."""
    if count < 1:
        raise ValueError('expected at least one packet')
    packets = {NZ: [packet(size, i) for i in range(count)]}
    if dual:
        packets[BRIDGE] = [bridged(pdu) for pdu in packets[NZ]]
    source = atm.CellSource(lead_in=link.LEAD_IN)
    for group in zip(*packets.values()):
        streams = [aal5.segment(pdu, vpi=vc[0], vci=vc[1]) for vc, pdu in zip(packets, group)]
        for row in zip_longest(*streams):
            for cell in row:
                if cell is not None:
                    source.submit(*cell)
    tx = pmstc.Transmitter(config, {0: source.take})
    align = atm.Delineator()
    rx = pmstc.Receiver(config, {0: align.push})
    filters = {vc: aal5.Reassembler(vci=vc[1], vpi=vc[0]) for vc in (*packets, OVERSEAS)}
    received = {vc: [] for vc in filters}

    def on_cell(cell):
        for vc, sink in filters.items():
            pdu = sink.push(cell)
            if pdu is not None:
                received[vc].append(pdu)

    align.on_cell = on_cell
    traffic = [pdu for stream in packets.values() for pdu in stream]
    for _ in range(link.framed_symbols(config, traffic)):
        rx.symbol(tx.symbol())
    if any(received[vc] != stream for vc, stream in packets.items()) or any(sink.errors for sink in filters.values()):
        raise RuntimeError('PPPoA burst did not round-trip')
    return {vc: len(pdus) for vc, pdus in received.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--metres', type=int, default=500)
    parser.add_argument('--delay', type=int, choices=(8, 16), default=8)
    parser.add_argument('--large', action='store_true', help='allow 24000-byte interleaver')
    args = parser.parse_args()
    if args.metres <= 0:
        parser.error('expected positive loop length')
    loop = g9961.Loop('PIC', [('section', 26, args.metres)])
    configs = [nz_adsl.framing(nz_adsl.capacity(loop, '2+', d), d, nsc,
                               large=args.large, delay_ms=args.delay)
               for d, nsc in [('down', 512), ('up', 32)]]
    if None in configs:
        parser.error('no framing witness in both directions')
    down, up = (float(c.paths[0].net_rate()) for c in configs)
    print(f'Bearer down/up {down/1000:.2f}/{up/1000:.2f} kbit/s; ACK {cells(40)} cells')
    print('IP size  cells  TCP ceiling kbit/s: ACK every 1 / every 2')
    for size in (1478, 1479, 1492, 1500):
        rates = [ceiling(down, up, size, n)/1000 for n in (1, 2)]
        print(f'{size:7} {cells(size):6} {rates[0]:14.2f} / {rates[1]:8.2f}')
    got = replay(configs[0])
    print(f'1500-byte IP burst: 0/100 {got[NZ]}/8 intact; 8/35 {got[OVERSEAS]}/8 selected')
    both = replay(configs[0], size=1492, dual=True)
    print(f'1492-byte IP shared burst: 0/100 {both[NZ]}/8; 0/110 {both[BRIDGE]}/8; '
          f'8/35 {both[OVERSEAS]}/8 selected')


if __name__ == '__main__':
    main()
