"""Run the DSL-502T: its own firmware on both processors, and a line between it and an exchange.

The router's processor boots Linux from the firmware image. Its ADSL driver
downloads the DSP firmware and runs the line bench's DSP through the same
memory window and mailbox as on the real chip. PPP then connects over the line
to a modelled exchange, and the router's web interface shows all of it.

python -m tools.ar7.modem IMAGE DSP opens the web interface on this computer only.
"""
import argparse
import base64
import http.client
import http.server
import os
from pathlib import Path
import signal
import socket
import threading

from . import exchange, internet, line, usbport
from .dspport import SELECT, WINDOW, DspPort, Select
from .loop import CLOCK_RANGE, noise_snr, parse_crosstalk, parse_loop
from .mailbox import HOST_ACTREQ, inspect
from .router import IRQ_DSP, RESET, Router
from .tidsl import parse

DSP_RUN = 1 << 23
ARCHIVE = range(0x14000000, 0x18000000)     # Link addresses of code and tables outside the DSP.
FACTORY_LOGIN = "Basic " + base64.b64encode(b"admin:admin").decode()


class LiveDriver:
    """The router as the bench's host: see line.replay.

    `speeds` are how much faster the router's clock runs than the DSP's, while
    training and once connected. The bench is slower than real time, slowest
    when connected, and people wait for the web pages."""

    def __init__(self, router, image, network, speeds=(4, 40), idle=lambda: None):
        self.router, self.image, self.exchange, self.idle = router, image, network, idle
        self.layout = inspect(image)
        self.port = DspPort(lambda on: router.interrupts.set(IRQ_DSP, on), self.wrote)
        self.port.private = set(self.archive_pointers())
        router.extra = [(WINDOW, WINDOW + 0x1000000, self.port), (SELECT, SELECT + 0x10000, Select(self.port))]
        router.devices += router.extra
        router.on_reset = self.on_reset
        self.frame_cycles = [round(router.HZ * speed / line.FRAME_RATE) for speed in speeds]
        self.connected = self.answered = self.started = False
        self.stopped = True
        self.seen, self.commands = 0, []

    def on_reset(self, old, new):
        if old & DSP_RUN and not new & DSP_RUN:
            self.port.reset()
            self.connected, self.started, self.stopped = False, False, True
        elif new & DSP_RUN and not old & DSP_RUN:
            self.started = True

    def data(self):
        """The firmware's initial data memory, as (address, bytes)."""
        return [(s.address, self.image.payload(s)) for s in self.image.sections
                if s.kind == "resident" and s.address >> 24 == 0x80]

    def archive_pointers(self):
        """Words that locate the overlay pages. The driver puts its own copy's
        address there, which the bench's DSP must not see."""
        return [start + i for start, data in self.data() for i in range(-start & 3, len(data) - 3, 4)
                if int.from_bytes(data[i:i + 4], "little") in ARCHIVE]

    def wait(self, ready, seconds=float("inf")):
        """Run the router alone until `ready()`. Returns whether it came to that."""
        end = self.router.cycles + seconds * self.router.HZ
        while not ready():
            if self.router.cycles >= end:
                return False
            self.router.run(50000)
            self.idle()
        return True

    def settings(self):
        """What the driver changed in the firmware's data before the start, as (address, byte)."""
        memory = self.port.memory[0x80000000]
        return [(at, memory[at & 0xFFFFFF]) for start, data in self.data() for at, byte in enumerate(data, start)
                if memory[at & 0xFFFFFF] != byte and at & ~3 not in self.port.private]

    def attach(self, cpu):
        """Hand the driver a DSP that the bench has started from the same image.

        The bench's start-up already asked the firmware to connect."""
        cpu.ram_bytes.update(self.settings())
        self.answered = self.connected = self.started = self.stopped = False
        self.seen = 0
        self.port.cpu = cpu
        self.port.signal(1)

    def wrote(self, address, size, value):
        """A driver write to the running DSP: note commands, and drop the start-up's second request."""
        if address != self.layout.control:
            return
        cpu, slot = self.port.cpu, value - 1 & 7
        command = bytes(cpu.guest_byte(self.layout.command_ring + 4 * slot + i) or 0 for i in range(4))
        self.commands.append(command)
        if not self.answered and command[0] == HOST_ACTREQ:
            self.answered = True
            cpu.ram_bytes[self.layout.control + 4] = value & 7

    def service(self, writes):
        """Pass on the interrupts that the firmware raised in this frame."""
        causes = 0
        for _, address, value in writes:
            if address == 0x020007A0:
                causes |= value
        if causes:
            self.port.signal(causes)

    def poll(self, cpu):
        """Run the router for a frame. Returns the firmware's new messages, which the driver also gets."""
        if self.stopped:
            return []
        self.port.cpu = cpu
        taken, end = [], cpu.guest_byte(self.layout.control + 12) & 7
        while self.seen != end:
            message = bytes(cpu.guest_byte(self.layout.response_ring + 4 * self.seen + i) for i in range(4))
            taken.append(message)
            if message[0] in (0, 3, 0x12, 0x13):
                self.connected = message[0] == 0x12
            self.seen = self.seen + 1 & 7
        if taken:
            self.port.signal(1)
        self.router.run(self.frame_cycles[self.connected])
        self.idle()
        return taken

    def redial(self, cpu):
        """Wait for the driver to ask an idle DSP to connect again."""
        self.port.cpu = cpu
        control = self.layout.control
        self.port.signal(1)
        return self.wait(lambda: self.stopped or cpu.guest_byte(control) != cpu.guest_byte(control + 4), 60) \
            and not self.stopped

    @property
    def upstream(self):
        cells = self.router.sar.cells
        while True:
            yield cells.popleft() if cells else None

    def downstream(self, cell):
        self.router.sar.receive(cell)


def connect(driver, loop="1000", snr=-140, crosstalk=(), **options):
    """Start the DSP when the driver does, and run the line until the driver stops it.

    Returns the bench's results, one for each connection."""
    if not driver.wait(lambda: driver.started, 60):
        raise RuntimeError("the router did not start its DSP")
    cpu, rate = line.boot(driver.image), 2 * line.FS
    driver.attach(cpu)
    return line.connections(
        cpu, line.waveform("c-tones", rate, 12000), 10**9, 10**9, rate=rate, handshake="duplex", fft_input=True,
        flag_delay_blocks=8, respond_to_tx=True, negotiate=True, showtime_superframes=10**7,
        frame_cycles=round(line.DSP_MHZ * 1e6 / line.FRAME_RATE), noise=line.Noise(*noise_snr(snr), crosstalk=crosstalk),
        network=parse_loop(loop), driver=driver, **options)


class Handler(http.server.BaseHTTPRequestHandler):
    """Pass requests on to the router, with its factory login unless the browser sends another.

    Once connected, the router's firewall accepts one new connection a second
    after a burst of five. So images, styles and scripts are kept, and only a
    few requests wait for the router at a time."""
    port, turns, kept = None, threading.BoundedSemaphore(4), {}

    def forward(self):
        fixed = self.command == "GET" and self.path.endswith((".gif", ".jpg", ".css", ".js"))
        answer = self.kept.get(self.path) if fixed else None
        if not answer:
            answer = self.ask()
            if fixed and answer and answer[0] == 200:
                self.kept[self.path] = answer
        self.close_connection = True
        if not answer:
            self.send_error(504, "No answer from the router")
            return
        status, reason, headers, content = answer
        self.send_response_only(status, reason)
        for name, value in headers:
            if name.lower() not in ("connection", "content-length", "transfer-encoding"):
                self.send_header(name, value)
        self.send_header("Content-Length", str(len(content)))
        try:
            self.end_headers()
            self.wfile.write(content)
        except ConnectionError:
            pass                        # The browser left.

    def ask(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        headers = {k: v for k, v in self.headers.items() if k.lower() not in ("connection", "accept-encoding")}
        headers.setdefault("Authorization", FACTORY_LOGIN)
        with self.turns:
            router = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
            try:
                router.request(self.command, self.path, body, headers)
                answer = router.getresponse()
                return answer.status, answer.reason, answer.getheaders(), answer.read()
            except (OSError, http.client.HTTPException):
                return None
            finally:
                router.close()

    do_GET = do_POST = do_HEAD = forward

    def log_message(self, *_):
        pass


class Console:
    """Print the router's serial console by the line."""

    def __init__(self, router):
        self.router, self.shown = router, 0

    def __call__(self):
        end = self.router.sent.rfind(b"\n", self.shown) + 1
        if end:
            print(self.router.sent[self.shown:end].decode("latin1").replace("\r", ""), end="", flush=True)
            self.shown = end


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("image", type=Path, help="the AU V1 firmware image of the router")
    parser.add_argument("dsp", type=Path, help="its ar0700xx.bin")
    parser.add_argument("--loop", default="1000", help="the copper pair, as in tools.ar7.line")
    parser.add_argument("--crosstalk", action="append", default=[], metavar="KIND:N",
                        help="crosstalk from N other pairs, as in tools.ar7.line")
    parser.add_argument("--clock-ppm", type=float, default=0.0, metavar="PPM",
                        help="how much faster the DSP's crystal is than the far end's")
    parser.add_argument("--port", type=int, default=8502, help="of the router's web interface")
    parser.add_argument("--far-port", type=int, help="also open the web page at the far end, through the router")
    parser.add_argument("--usb-port", type=int, nargs="?", const=usbport.PORT, metavar="PORT",
                        help=f"offer the USB port to an emulated PC on this TCP port ({usbport.PORT})")
    parser.add_argument("--internet", action="store_true",
                        help="let the far end reach the real internet, but not this computer or its networks "
                             "(needs libslirp)")
    parser.add_argument("--flash", type=Path, metavar="FILE", help="keep the router's settings in FILE")
    parser.add_argument("--quiet", action="store_true", help="do not print the router's console")
    options = parser.parse_args()
    try:
        parse_loop(options.loop)
    except ValueError as error:
        parser.error(f"--loop: {error}")
    try:
        crosstalk = tuple(map(parse_crosstalk, options.crosstalk))
    except ValueError as error:
        parser.error(f"--crosstalk: {error}")
    if abs(options.clock_ppm) > CLOCK_RANGE:
        parser.error(f"--clock-ppm must be within {CLOCK_RANGE} of 0")
    try:
        outside = internet.Internet() if options.internet else None
    except OSError as error:
        parser.error(f"--internet: {error}")
    kept = options.flash and options.flash.exists() and bytearray(options.flash.read_bytes())
    router = Router(options.image.read_bytes(), flash=kept or None)

    def stop(*_):
        # Not an exception: a device callback from the native core would lose it.
        if options.flash:
            options.flash.write_bytes(router.storage)
        os._exit(0)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    def say(text):
        print(f"[modem] {text}", flush=True)

    def progress(kind, *details):
        if kind == "mailbox" and driver.connected and details[1].startswith("12"):
            say("ADSL connected")
        elif kind == "stop":
            say(f"ADSL: {details[-1]}")
    tasks = [] if options.quiet else [Console(router)]
    if options.usb_port is not None:
        tasks.append(usbport.Socket(router, socket.create_server(("127.0.0.1", options.usb_port)), say))
    if outside:
        tasks.append(outside)

    def idle():
        for task in tasks:
            task()
    driver = LiveDriver(router, parse(options.dsp.read_bytes()), exchange.Exchange(on_event=say, outside=outside),
                        idle=idle)
    Handler.port = router.lan.listen(0)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", options.port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    say(f"http://127.0.0.1:{options.port}/ (Ctrl-C stops the router; the line takes about two minutes)")
    if options.usb_port is not None:
        say(f"the USB port is at 127.0.0.1:{options.usb_port}, for an emulated PC")
    if outside:
        say("the far end leads to the real internet; this computer and its networks are blocked")
    if options.far_port:
        router.lan.listen(options.far_port, exchange.WEB)
        say(f"http://127.0.0.1:{options.far_port}/ is the page at the far end of the line")
    while True:
        results = connect(driver, options.loop, crosstalk=crosstalk, progress=progress, clock_ppm=options.clock_ppm)
        if not driver.stopped:
            say(f"the DSP stopped: {results[-1].reason}")
            driver.wait(lambda: driver.stopped)


if __name__ == "__main__":
    main()
