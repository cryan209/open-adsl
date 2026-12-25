"""Offer the DSL-502T's USB port to an emulated PC, such as 86Box, over a local socket.

    python -m tools.ar7.usbport IMAGE [--port 15502]

The PC's own USB controller polls far too often to pass every transaction on.
So `Port` is the USB host of the modem, the program in the PC answers the PC's
host from queues, and only whole packets and requests cross the socket. This runs
the router alone; `modem.py --usb-port` offers the port with the line. See
"USB to an emulated PC" in README.md.
"""
import argparse
from pathlib import Path
import socket
import struct
import time

from .router import Router
from .usbhost import Stall, UsbError, UsbHost

PORT, VERSION, WINDOW = 15502, 1, 64    # WINDOW: packets each way that wait on an endpoint.
HEAD = struct.Struct("<BBH")            # Type, argument, and length of what follows.


class Port(UsbHost):
    """The host of `board`'s USB port on behalf of the PC at the other end of `link`."""

    def __init__(self, board, link):
        super().__init__(board)
        link.setblocking(False)
        self.link, self.received, self.unsent = link, b"", b""
        self.plugged = self.configured = False
        self.clear()
        self.send(b"V", VERSION)

    def clear(self):
        self.outgoing, self.room = {1: []}, {1: WINDOW, 2: WINDOW}

    def send(self, kind, argument=0, data=b""):
        self.unsent += HEAD.pack(kind[0], argument, len(data)) + data

    def exchange(self):
        """Move what the socket will take and give. False once the PC has gone."""
        try:
            while self.unsent:
                self.unsent = self.unsent[self.link.send(self.unsent):]
        except BlockingIOError:
            pass
        except OSError:
            return False
        try:
            while data := self.link.recv(65536):
                self.received += data
            return False
        except BlockingIOError:
            return True
        except OSError:
            return False

    def start(self):
        """Reset the modem's port and give it an address. The PC chooses the configuration."""
        self.configured = False
        self.reset()
        self.size = self.descriptor(1, length=8)[7]
        self.control(0, 5, 5)
        self.address = 5

    def plug(self):
        """Read what the modem says it is, and plug it into the PC."""
        self.start()
        device = self.descriptor(1, length=18)
        total, = struct.unpack_from("<H", self.descriptor(2, length=9), 2)
        configuration = self.descriptor(2, length=total)
        self.send(b"D", 0, device)
        self.send(b"C", 0, configuration)
        for index in range(1, max(device[14:17]) + 1):
            self.send(b"S", index, self.text(index).encode("ascii", "replace"))
        self.send(b"P")
        self.plugged = True

    def unplug(self):
        self.plugged = self.configured = False
        self.clear()
        self.send(b"U")

    def message(self, kind, argument, data):
        if not self.plugged:                # Sent before the PC heard of the unplugging.
            return
        if kind == b"R":
            self.clear()
            self.start()
            self.send(b"R", argument)
        elif kind == b"F":
            self.control(0, 9, argument)
            self.toggles = {k: v for k, v in self.toggles.items() if not k & 15}
            self.configured = bool(argument)
        elif kind == b"C":
            request, body = data[:8], data[8:]
            kind, number, value, index, length = struct.unpack("<BBHHH", request)
            try:
                answer = self.control(kind, number, value, index, body, length if kind & 0x80 else 0)
            except Stall:
                self.send(b"N", argument)
            else:
                self.send(b"A", argument, answer)
        elif kind == b"O" and argument in self.outgoing:
            self.outgoing[argument].append(data)
        elif kind == b"I" and argument in self.room:
            self.room[argument] += 1

    def move(self):
        """Pass on what has arrived from both sides."""
        while len(self.received) >= HEAD.size:
            kind, argument, length = HEAD.unpack_from(self.received)
            if len(self.received) < HEAD.size + length:
                break
            data = self.received[HEAD.size:HEAD.size + length]
            self.received = self.received[HEAD.size + length:]
            self.message(bytes((kind,)), argument, data)
        if not self.configured:
            return
        for endpoint, packets in self.outgoing.items():
            while packets and self.out(endpoint, packets[0]):
                packets.pop(0)
                self.send(b"O", endpoint)
        for endpoint in self.room:
            while self.room[endpoint] and (data := self.in_(endpoint)) is not None:
                self.room[endpoint] -= 1
                self.send(b"I", endpoint, data)

    def poll(self):
        """Do what is due now. False once the PC has gone."""
        try:
            if self.plugged and not self.board.usb.attached:
                self.unplug()
            elif not self.plugged and self.board.usb.attached:
                self.plug()
            self.move()
        except UsbError:                    # The modem restarted, or its driver has stopped.
            if self.plugged:
                self.unplug()
        return self.exchange()


class Socket:
    """Offers `board`'s USB port on the listening socket `server`, to one PC at a time.

    Call it often between runs of the board. It runs the board itself while the
    modem answers a control request."""

    def __init__(self, board, server, say=print):
        server.setblocking(False)
        self.board, self.server, self.say, self.port = board, server, say, None

    def __call__(self):
        if self.port is None:
            try:
                self.port = Port(self.board, self.server.accept()[0])
            except BlockingIOError:
                return
            self.say("The PC has connected.")
        elif not self.port.poll():
            self.close()
            self.say("The PC has gone.")

    def close(self):
        if self.port:
            self.port.link.close()
            self.port = None


def serve(board, server, stop=lambda: False, say=print):
    """Run `board` at its real speed, without a line, for one PC at a time."""
    usb, step = Socket(board, server, say), board.HZ // 1000
    due = time.monotonic()
    while not stop():
        usb()
        before = board.cycles
        board.run(step)
        due = max(due + (board.cycles - before) / board.HZ, time.monotonic() - 0.1)
        time.sleep(max(0, due - time.monotonic()))
    usb.close()


def main():
    p = argparse.ArgumentParser(description="Offer the DSL-502T's USB port to an emulated PC.")
    p.add_argument("image", type=Path, help="the router's flash image")
    p.add_argument("--port", type=int, default=PORT, help="TCP port, on this computer only")
    args = p.parse_args()
    with socket.create_server(("127.0.0.1", args.port)) as server:
        board = Router(args.image.read_bytes())
        print(f"The modem is starting; its USB port is at 127.0.0.1:{args.port}.")
        try:
            serve(board, server)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
