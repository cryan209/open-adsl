"""Run the DSL-502T's own web interface from its router image.

    python -m tools.ar7.webui IMAGE QEMU_USER_STATIC_DEB [--bench AR0700XX.BIN --loop 4000]

The router's MIPS programs run under QEMU user mode in a container without any
network; http://127.0.0.1:PORT reaches the modem's thttpd through `docker exec`.
With --bench, the DSP firmware runs on the line bench at the same time and the
interface shows what the driver would read from its memory. See "Web interface"
in README.md.
"""
import argparse
import base64
import hashlib
import http.server
import io
import multiprocessing
import queue
import signal
import struct
import subprocess
import sys
import tarfile
import threading
import time

from .squashfs_v1 import SquashV1, _uint

FILESYSTEM = 0x81000                      # in DSL-502T V3.00B02.NZ
QEMU_SHA256 = "e420c417c12b42ca774795b62888d5388da0e08c1ef263dea1490e5ce4e32a0b"
MODEM, RELAY, IMAGE = "ar7-webui", "ar7-webui-relay", "ar7-webui:root"
FACTORY_LOGIN = "Basic " + base64.b64encode(b"admin:admin").decode()

# translate.c picks 0xe0 (allow unaligned access) or 0 (raise SIGBUS). The
# router's kernel fixes unaligned accesses up, and cm_logic relies on it.
ALIGNMENT = struct.pack("<3I", 0x52801C01, 0xF2547463, 0x1A8103E1)
ALLOW_UNALIGNED = ALIGNMENT[:8] + struct.pack("<I", 0xD503201F)

BOOT = """#!/bin/sh
touch /dev/ticfg /var/tmp/TZ
mkdir /var/ticfg /var/led_mod
echo 0 > /var/led_mod/ar7reset
exec /usr/bin/cm_pc
"""

RELAY_PROGRAM = """
import os, socket, threading
s = socket.create_connection(("127.0.0.1", 80), 10); s.settimeout(None)
def up():
    while (b := os.read(0, 65536)): s.sendall(b)
threading.Thread(target=up, daemon=True).start()
while (b := s.recv(65536)): os.write(1, b)
"""

SETUP = """set -e
mkdir /q /m; dpkg-deb -x /in/qemu.deb /q
tar xf /in/root.tar -C /m; tar xf /m/var.tar -C /m; tar xf /in/status.tar -C /m
cp /in/qemu /m/qemu 2>/dev/null || cp /q/usr/bin/qemu-mipsel-static /m/qemu
cp /bin/dash /m/bin/hostsh; mkdir -p /m/lib/aarch64-linux-gnu
cp /lib/ld-linux-aarch64.so.1 /m/lib/; cp /lib/aarch64-linux-gnu/libc.so.6 /m/lib/aarch64-linux-gnu/
"""


def allow_unaligned(qemu):
    if qemu.count(ALIGNMENT) != 1:
        raise ValueError("this QEMU build has no single alignment switch to change")
    return qemu.replace(ALIGNMENT, ALLOW_UNALIGNED)


def redirect_driver_files(program):
    """Read the DSL driver's /proc files from /var, where they can be supplied."""
    for name in (b"avalanche/", b"ticfg/", b"led_mod/"):
        program = program.replace(b"/proc/" + name, b"/var//" + name)
    return program


# The router's name and number for each mode, from its tiatm.o. The driver
# reports the firmware's modes 2 (G.dmt) and 0x80 (T1.413) as 3 and 2.
SCHEMES = (("NO_MODE", 0), ("ADSL_G.dmt", 3), ("ADSL_G.lite", 4),
           ("ADSL_ANSI_T1.413", 2), ("MULTI_MODE", 1))
MODES = {2: 3, 0x80: 2}
IDLE = dict(state="IDLE")


def modem_stats(status):
    """/proc/avalanche/avsar_modem_stats in tiatm.o's layout, from driver.Driver.read()."""
    get = status.get

    def row(*pairs):
        return "".join(f"\t{label}\t{value}" for label, value in pairs) + "\n"
    # Printed with %u after an integer halving, so 14.5 dB shows as 14.
    whole = {name: int(get(name, 0)) & 0xFFFFFFFF for name in (
        "down_attenuation", "down_margin", "up_attenuation", "up_margin")}
    up, down = get("up_cells", {}), get("down_cells", {})
    text = "\nAR7 DSL Modem Statistics:\n--------------------------------\n[DSL Modem Stats]\n"
    text += row(("US Connection Rate:", get("up_rate", 0)), ("DS Connection Rate:", get("down_rate", 0)))
    text += row(("DS Line Attenuation:", whole["down_attenuation"]), ("DS Margin:\t", whole["down_margin"]))
    text += row(("US Line Attenuation:", whole["up_attenuation"]), ("US Margin:\t", whole["up_margin"]))
    text += row(("US Payload :\t", 48 * up.get("good", 0)), ("DS Payload:\t", 48 * down.get("good", 0)))
    text += row(("US Superframe Cnt :", get("up_superframes", 0)),
                ("DS Superframe Cnt:", get("down_superframes", 0)))
    text += row(("US Transmit Power :", 0), ("DS Transmit Power:", 0))     # Not worked out here.
    text += row(("LOS errors:\t", get("los", 0)), ("SEF errors:\t", get("sef", 0)))
    text += row(("Frame mode:\t", get("framing", 0)), ("Max Frame mode:\t", get("max_framing", 0)))
    text += row(("Trained Path:\t", get("path", 0)),
                ("US Peak Cell Rate:", get("up_rate", 0) * 1000 // 8 // 53))
    text += row(("Trained Mode:\t", MODES.get(get("mode", 0), get("mode", 0))), ("Selected Mode:\t", 1))
    for title, path in (("Upstream (TX) Interleave", "up_interleaved"),
                        ("Downstream (RX) Interleave", "down_interleaved"),
                        ("Upstream (TX) Fast", "up_fast"), ("Downstream (RX) Fast", "down_fast")):
        crc, fec, ncd, lcd, hec = (get(path, {}).get(n, 0) for n in ("crc", "fec", "ncd", "lcd", "hec"))
        text += (f"\n\t[{title} path]\n\tCRC: \t{crc}\tFEC: \t{fec}\tNCD: \t{ncd}\n"
                 f"\tLCD: \t{lcd}\tHEC: \t{hec}\n")
    text += (f"\n[ATM Stats]\n\t[Upstream/TX]\n\tGood Cell Cnt:\t{up.get('good', 0)}\n"
             f"\tIdle Cell Cnt:\t{up.get('idle', 0)}\n\n"
             f"\n\t[Downstream/RX)]\n\tGood Cell Cnt:\t{down.get('good', 0)}\n"
             f"\tIdle Cell Cnt:\t{down.get('idle', 0)}\n\tBad Hec Cell Cnt:\t{down.get('bad_hec', 0)}\n"
             f"\tOverflow Dropped Cell Cnt:\t{down.get('overflow', 0)}\n\n[SAR AAL5 Stats]\n")
    for name in ("PDU's", "Total Bytes", "Total Error Counts"):
        text += f"\tTx {name}:\t0\n\tRx {name}:\t0\n"
    text += "\n[OAM Stats]\n"
    for end in ("Near", "Far"):
        text += f"\t{end} End F5 Loop Back Count:\t0\n\t{end} End F4 Loop Back Count:\t0\n"
    return text


def _add(tar, path, data=b"", mode=0o644, kind=tarfile.REGTYPE, link=""):
    info = tarfile.TarInfo(path.lstrip("/"))
    info.type, info.mode, info.linkname, info.size = kind, mode, link, len(data)
    tar.addfile(info, io.BytesIO(data))


def root_filesystem(image, offset=FILESYSTEM):
    """The router's files as a tar, each MIPS program behind a script that runs QEMU."""
    squash, out = SquashV1(image, offset), io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        def walk(key, parent):
            for name, child in sorted(squash._entries(key).items()):
                path = parent + "/" + name.decode("latin1")
                kind, position = squash._inode(child)
                if kind == 1:
                    _add(tar, path, mode=0o755, kind=tarfile.DIRTYPE)
                    walk(child, path)
                elif kind == 2:
                    data = squash.read_file(path)
                    program = data[:4] == b"\x7fELF"
                    if program and not path.startswith("/lib/"):
                        _add(tar, "/real" + path, redirect_driver_files(data), 0o755)
                        # Without ATM in the kernel pppd exits at once and is restarted.
                        wait = "sleep 30\n" if path == "/usr/sbin/pppd" else ""
                        data = (f'#!/bin/hostsh\n{wait}exec /qemu -0 "$0" /real{path} "$@"\n').encode()
                    _add(tar, path, data, 0o755 if program or data[:2] == b"#!" else 0o644)
                elif kind == 3:
                    length = _uint(squash.inode_data, position + 3, 2)
                    target = squash.inode_data[position + 5:position + 5 + length]
                    _add(tar, path, kind=tarfile.SYMTYPE, link=target.decode("latin1"))
        walk(squash.root, "")
        _add(tar, "/tmp", mode=0o1777, kind=tarfile.DIRTYPE)
        _add(tar, "/boot.sh", BOOT.encode(), 0o755)
    return out.getvalue()


def driver_files(status=IDLE, folder="/var/avalanche"):
    """What the DSL driver would report; an empty circuit table stops the VPI/VCI search."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        _add(tar, folder, mode=0o755, kind=tarfile.DIRTYPE)
        for name, text in (("modem_stats", modem_stats(status)),
                           ("modem_training", f"{status['state']}\n0\nfailTrains={status.get('failures', 0)}\n"),
                           ("dsl_modulation_schemes",
                            "".join(f"{n}\t\t\t{v:#x}\n" for n, v in SCHEMES)),
                           ("pvc_table", "")):
            _add(tar, folder + "/avsar_" + name, text.encode())
    return out.getvalue()


def publish(status):
    """Replace the running modem's driver files, each in one step."""
    subprocess.run(("docker", "exec", "-i", MODEM, "/bin/sh", "-c",
                    "cd / && tar xf - && mv /var/new/* /var/avalanche/"),
                   input=driver_files(status, "/var/new"), capture_output=True, timeout=30)


def run_bench(dsp, loop, faults, statuses, interval=64):
    """Keep the DSP firmware connected over `loop`, redialling whenever it goes idle."""
    from . import line
    from .driver import Driver
    from .loop import noise_snr, parse_loop
    from .tidsl import parse
    driver, frame = Driver(), 0

    def watch(cpu, messages):
        nonlocal frame
        for message in messages:
            driver.message(message)
        if messages or frame % interval == 0:
            statuses.put(driver.read(cpu))
        frame += 1
    rate = 2 * line.FS
    results = line.connections(
        line.boot(parse(dsp)), line.waveform("c-tones", rate, 12000), 10**9, 10**9,
        rate=rate, handshake="duplex", fft_input=True, flag_delay_blocks=8, respond_to_tx=True,
        negotiate=True, showtime_superframes=10**7,
        frame_cycles=round(line.DSP_MHZ * 1e6 / line.FRAME_RATE),
        noise=line.Noise(*noise_snr(-140)), network=parse_loop(loop), faults=faults, watch=watch)
    statuses.put(results[-1].reason)


def feed(statuses, bench):
    """Pass the bench's latest status on, at most once a second."""
    shown = None
    while True:
        try:
            status = statuses.get(timeout=1)
            while not statuses.empty():
                status = statuses.get()
        except queue.Empty:
            if bench.is_alive():
                continue
            status = "the bench stopped"
        stopped = isinstance(status, str)
        if stopped:
            print("DSP bench:", status, flush=True)
            status = IDLE
        try:
            publish(status)
        except subprocess.TimeoutExpired:
            pass
        summary = f"{status['state']} {status.get('down_rate', 0)}/{status.get('up_rate', 0)} kbit/s"
        if summary != shown:
            print("DSP bench:", summary, flush=True)
            shown = summary
        if stopped:
            return
        time.sleep(1)


def docker(*arguments, **options):
    return subprocess.run(("docker", *arguments), check=True, stdout=subprocess.PIPE, **options).stdout


def remove():
    for name in (RELAY, MODEM):
        subprocess.run(("docker", "rm", "-f", name), capture_output=True)


def start(image, package):
    if hashlib.sha256(package).hexdigest() != QEMU_SHA256:
        raise ValueError("not the qemu-user-static package this was written for")
    remove()
    limits = ("--network", "none", "--memory", "512m", "--pids-limit", "200")
    docker("run", "-d", "--name", MODEM, *limits, "debian:bookworm-slim", "sleep", "infinity")
    try:
        def put(name, data):
            docker("exec", "-i", MODEM, "sh", "-c", f"mkdir -p /in; cat > /in/{name}", input=data)
        put("qemu.deb", package)
        put("root.tar", root_filesystem(image))
        put("status.tar", driver_files())
        docker("exec", MODEM, "sh", "-c", SETUP)
        put("qemu", allow_unaligned(docker("exec", MODEM, "cat", "/m/qemu")))
        docker("exec", MODEM, "sh", "-c", "cat /in/qemu > /m/qemu")
        root = docker("exec", MODEM, "tar", "-C", "/m", "-cf", "-", ".")
        docker("import", "--platform", "linux/arm64", "-", IMAGE, input=root)
        docker("rm", "-f", MODEM)
        docker("run", "-d", "--name", MODEM, *limits, "--log-opt", "max-size=5m",
               "-w", "/", "-e", "PATH=/sbin:/bin:/usr/sbin:/usr/bin", IMAGE, "/bin/sh", "/boot.sh")
        docker("run", "-d", "--name", RELAY, "--network", "container:" + MODEM, "--memory", "256m",
               "python:3.13-slim", "sleep", "infinity")
    except BaseException:
        remove()
        raise


class Handler(http.server.BaseHTTPRequestHandler):
    def forward(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        dropped = ("connection", "authorization", "accept-encoding", "if-modified-since")
        headers = [(k, v) for k, v in self.headers.items() if k.lower() not in dropped]
        headers += [("Authorization", FACTORY_LOGIN), ("Connection", "close")]
        request = f"{self.command} {self.path} HTTP/1.0\r\n"
        request += "".join(f"{k}: {v}\r\n" for k, v in headers) + "\r\n"
        try:
            answer = subprocess.run(
                ("docker", "exec", "-i", RELAY, "timeout", "30", "python", "-c", RELAY_PROGRAM),
                input=request.encode("latin1") + body, capture_output=True, timeout=40).stdout
        except subprocess.TimeoutExpired as error:
            answer = error.stdout
        self.close_connection = True
        self.wfile.write(answer or b"HTTP/1.0 504 No answer\r\n\r\nNo answer from the modem\n")

    do_GET = do_POST = do_HEAD = forward


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("image", type=argparse.FileType("rb"))
    parser.add_argument("qemu", type=argparse.FileType("rb"), help="Debian qemu-user-static arm64 .deb")
    parser.add_argument("--bench", type=argparse.FileType("rb"), metavar="DSP",
                        help="run this AU V1 ar0700xx.bin on the line bench and show its status")
    parser.add_argument("--loop", default="1000", help="the bench's copper pair, as in tools.ar7.line")
    parser.add_argument("--drop", action="append", default=[], metavar="START:LENGTH[:WAY]",
                        help="lose the signal, as in tools.ar7.line; the modem redials by itself")
    parser.add_argument("--port", type=int, default=8502)
    options = parser.parse_args()
    from .loop import Fault, parse_loop
    try:
        parse_loop(options.loop)
        faults = tuple(Fault.parse(text, False) for text in options.drop)
    except ValueError as error:
        parser.error(f"--loop/--drop: {error}")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))   # So that `finally` runs.
    server = http.server.ThreadingHTTPServer(("127.0.0.1", options.port), Handler)
    start(options.image.read(), options.qemu.read())
    print(f"http://127.0.0.1:{options.port}/ (ready in about 15 s; Ctrl-C stops the modem)", flush=True)
    bench = None
    if options.bench:
        statuses = multiprocessing.Queue()
        bench = multiprocessing.Process(target=run_bench, daemon=True, args=(
            options.bench.read(), options.loop, faults, statuses))
        bench.start()
        threading.Thread(target=feed, args=(statuses, bench), daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if bench:
            bench.terminate()
        remove()


if __name__ == "__main__":
    main()
