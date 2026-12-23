"""2230 initialization supervisor, exchange completion and showtime handoff."""
from contextlib import contextmanager
from struct import pack

from gdmt_data import FRAMES, tone_order
from .training_gain import GainRam, RuntimeFeq
from .training_runtime import RuntimeIndicators, RuntimePath, RuntimeStatistics
from .training_timers import TIMER_TASK, MODEM_TASK
from .training_tx import immediate


class MapMismatch(RuntimeError):
    """The guest programmed a runtime QAM map that differs from the negotiated table."""

    def __init__(self, direction, programmed, negotiated):
        super().__init__(f"Nokia {direction} map disagrees with negotiated B&G")
        self.direction = direction
        self.programmed = tuple(programmed)    # (carrier, bits) in mapper order
        self.negotiated = tuple(negotiated)    # (carrier, bits) in tone order


# Direction, controller descriptor, modeled aperture, C9 count locations.
RUNTIME_PORTS = {
    0x178D0: ("rx", 0x22FC, 0x4000, (17, 38)),
    0x17A6A: ("tx", 0x6690, 0x4200, (15,)),
}


class Supervisor:
    """Let the modem sequence its child tasks against modeled DSP services."""

    def __init__(self, exchange, *, boot_pilot=None):
        if boot_pilot:
            self.pilot = boot_pilot
            self.irq = None
            self.programs = {}
            self.maps = {}
            self.gains = GainRam(boot_pilot.boot_receiver.modem, None, None)
            self.feq = RuntimeFeq(boot_pilot, None)
            return
        self.exchange = exchange
        self.pilot = exchange.pilot
        self.n = n = self.pilot.native
        self.itf = itf = exchange.itf
        self.caps = n._r32(itf + 8)
        self.path = []
        self.programs = {}
        self.maps = {}
        self.tx_states = []
        # Bind the native DSTU register descriptors, including the
        # counter reload and synchronous schedule swap controls.
        with exchange.irq.installed(itf):
            timer = n._call(0x1A294, 0, itf)
            n._w32(itf + 0xBC, n._call(0x16FA0, 0, itf))
        # Keep the training TX program in a reserved bank window.
        n._w32(timer + 0x90, 0x1000)
        n._w32(n._r32(self.pilot.training + 4) + 0xC0, timer)
        n._w32(itf + 0xC0, timer)
        # The runtime program descriptors live inside the DSP controller.
        # Keep both uploads separate from the training TX program at 0x1000.
        # Match 0x17508 and the initial revision at 0x17584. The PM
        # callback reads this halfword when selecting its CRC gates.
        port = n._alloc(0x6CDC)
        n.cpu.mem_write(port + 0x6CD4, pack("<H", 0x1A01))
        self.gains = GainRam(n, itf, port)
        self.feq = RuntimeFeq(self.pilot, port)
        for _, descriptor, offset, _ in RUNTIME_PORTS.values():
            # An unwritten port must not look like a zero-terminated upload.
            n.cpu.mem_write(exchange.irq.bank + offset, b"\xff" * 0x200)
            n._w32(port + descriptor + 4, itf)
            n._w32(port + descriptor + 0x88, offset)
        # RX demapper and TX mapper subobjects at 0x1787c / 0x17a18.
        for base in (port, port + 0x102C, port + 0x24D0):
            n._w32(base + 4, itf)
        n._w32(itf + 0x40, port)
        # Bank-select bits reset low: 0xcd78 and 0xed0c target bank 1.
        for base, offset in ((port + 0x158, 0x700), (port + 0x24A0, 0x710)):
            n._w32(base + 4, itf)
            for i in range(4):
                n.cpu.mem_write(base + 8 + i * 8, pack("<II", exchange.irq.bank, offset // 2 + 2 * i))
        for base, control, program, offset in ((port + 0x10DC, 0x1200, 0x1210, 0x612),
                                               (port + 0x2578, 0x40F8, 0x4108, 0x502)):
            n.cpu.mem_write(base + control, pack("<II", exchange.irq.bank, offset // 2))
            n._w32(base + program, exchange.irq.bank)
        # Capability-driven line interface and trellis enables at the
        # tail of the RX and TX configuration routines.
        for offset in (0xED0, 0x24C8):
            n._w32(port + offset + 4, itf)
        # Use the embedded RX/TX line-interface constructors. They bind
        # the real 0xc00/0xc20 controls and the rate-dependent 0xc04 pair.
        with exchange.irq.installed(itf):
            # SachemAccess::setSyncPeriod uses the low seven bits of
            # each DSTU control. Recreate the descriptors from 0x1753c/52.
            for offset, address in ((0x10, 0x20E), (0x1C, 0x24E)):
                n._call(0xA69C, port + offset, itf, address, 0x2C, stack=(0, 0x7F))
            n._call(0x17800, port, 127, 127)
            n._call(0x18244, port + 0x2450, itf)
            n._call(0x18420, port + 0x6CAC, itf)
            n._call(0x18314, port + 0x2450)
            exchange.irq.init_main_mask(itf)
        status = n._alloc(0x100)
        n._w32(itf + 0x84, status)
        n._w32(status + 4, itf)
        n._w32(self.caps + 4, itf)
        n._w32(itf + 0x1C, self.pilot.training)
        for offset, ctor in ((0x20, 0x293EC), (0x28, 0x3155C), (0x2C, 0x300E4), (0x14, 0x113E0)):
            n._w32(itf + offset, n._call(ctor, 0, itf))
        self.parent = n._r32(itf + 0x14)
        self.online = n._r32(itf + 0x2C)
        self.irq = exchange.irq
        # Enter after G.hs. Event zero should move the modem from 4 to 6.
        n.cpu.mem_write(self.caps + 0x301, b"\x04")
        with self.services():
            n._call(0x2CB80, self.caps, 0)
        self.check(0)

    @property
    def prepared(self):
        return list(self.programs)

    def _uploaded(self, pc):
        """Require a complete guest upload and a compatible superframe cadence."""
        direction, _, offset, counts = RUNTIME_PORTS[pc]
        self._program(direction, self.irq.rd, offset, counts)

    def _program(self, direction, read, offset, counts):
        words = []
        for index in range(256):
            word = read(offset + 2 * index)
            if word == 0xFFFF:
                break
            words.append(word)
            if not word:
                break
        if len(words) <= max(counts) + 1 or words[-1] != 0:
            raise RuntimeError(f"incomplete Nokia {direction} runtime program")
        if any(immediate(words[i]) != FRAMES for i in counts):
            raise RuntimeError(f"incompatible Nokia {direction} superframe count")
        self.programs[direction] = tuple(words)

    def _check_map(self, direction, offset, table):
        """Check the guest's ordered QAM rows, including trellis pair padding."""
        words = []
        boot = self.pilot.sachem.boot_medley
        read = boot.modem.dsp.word if boot else self.irq.rd
        for i in range(0x102):
            word = read(offset + 2 * i)
            words.append(word)
            if word == 0xFC00:
                break
        else:
            raise RuntimeError(f"unterminated Nokia {direction} map")
        # 0xd42a and 0x12374 pack bits, two PR signs and carrier index.
        # Exclude pilot/monitor commands and the odd-carrier pair filler.
        rows = [(w & 255, w >> 10) for w in words if 2 <= w >> 10 <= 15]
        bits = {k: entry.bits for k, entry in enumerate(table, 1)}
        expected = [(k, bits[k]) for k in tone_order(bits)]
        if rows != expected or words.count(0x0401) != len(rows) % 2:
            raise MapMismatch(direction, rows, expected)
        self.maps[direction] = tuple(words)

    @property
    def state(self):
        boot = self.pilot.boot_receiver
        if boot:
            return boot.state
        return self.n.cpu.mem_read(self.caps + 0x301, 1)[0]

    def check(self, expected):
        stage = self.n._r32(self.parent + 0x10)
        if stage != expected or self.state != 6:
            raise RuntimeError(f"Nokia initialization state {self.state}, stage {stage}, expected {expected}")
        self.path.append(stage)

    def advance(self, expected):
        with self.services():
            self.n._call(0x2BF34, self.parent)
        self.check(expected)

    @contextmanager
    def services(self, *, medley=False):
        from unicorn import UC_HOOK_CODE

        n = self.n
        # The bench already supplies these child tasks' acquisition hardware.
        children = [n._r32(self.itf + off) for off in (0x1C, 0x20)]
        starts = [n._r32(n._r32(child) + 8) & ~1 for child in children]
        # Earlier exchange setup only; both runtime configuration routines
        # now run from entry to return without skipping any instructions.
        jumps = {0x31628: 0x31646, 0x2B0C6: 0x2B0DA, 0x2B0F6: 0x2B15E, 0x2B174: 0x2B180}
        # Hardware, host notifications, background monitoring and statistics.
        services = (0x16C10, 0x151B0, 0x13E0C, 0xF9E4, 0xF9F8,
                    0xC9E4, 0xCA50, 0xCA78, 0x151D8, 0x1A8B0,
                    0x14EA4, 0x1AA28, 0x1B6E4, 0x1B154, 0xB78C,
                    0x172CC, 0x16354, 0x2CE5C, 0x68D0)

        if self.pilot.native_indicators:
            # Run the state-9 subscription at 0x2ce6a through 0x2ce70.
            # Skip unrelated startup services on either side of it.
            services = tuple(pc for pc in services if pc != 0x2CE5C)
            jumps.update({0x2CE60: 0x2CE6A, 0x2CE74: 0x2CEB8})

        def service(cpu, pc, *_):
            if pc == 0x68AC:
                n._return(n._alloc(cpu.reg_read(n.arm.UC_ARM_REG_R0)))
            elif pc in RUNTIME_PORTS:
                self._uploaded(pc)
            elif pc in jumps:
                cpu.reg_write(n.arm.UC_ARM_REG_PC, jumps[pc] | 1)
            else:
                n._return(0)

        hooks = []
        try:
            if medley:
                services = tuple(pc for pc in services if pc not in (0xF9F8, 0x14EA4))
            for pc in (*starts, *jumps, *RUNTIME_PORTS, *services, 0x68AC):
                hooks.append(n.cpu.hook_add(UC_HOOK_CODE, service, begin=pc, end=pc))
            with self.irq.installed(self.itf):
                yield
        finally:
            for hook in hooks:
                n.cpu.hook_del(hook)

    @property
    def tx_state(self):
        return self.n._r32(self.n._r32(self.itf + 0x28) + 8)

    def transmitted(self, label):
        """Raise the sequence IRQ subscribed by the ROM at 0x315e4."""
        with self.services(medley=label == "R-RATES1 sent"):
            self.irq.signal(0x168, 0, label, persistent=True)
        self.tx_states.append(self.tx_state)

    def registers(self):
        read = self.pilot.sachem.read
        return read(0x20E) & 0x7F, read(0x24E) & 0x7F

    def segue(self):
        """The peer completed C-SEGUE3. Deliver the armed RX completion."""
        boot = self.pilot.sachem.boot_medley
        dsp = boot.modem.dsp if boot else None
        if boot:
            self._program("rx", dsp.word, 0x4000, (17, 38))
        if self.registers() != (127, 68) or self.prepared != ["rx"]:
            raise RuntimeError("Nokia receiver did not accept the negotiated rate before C-SEGUE3")
        if boot:
            boot.segue_complete(0x160)
            self._program("tx", dsp.word, 0x3c00, (15,))
        else:
            self.n._w32(self.itf + 0x68, self.rx)
            self.n._w32(self.itf + 0x70, self.rx)
            self.n._w32(self.itf + 0x74, self.tx)
            with self.services():
                self.irq.signal(0x160, 2, "RX completion")
        if self.registers() != (68, 68) or self.prepared != ["rx", "tx"]:
            raise RuntimeError("Nokia transmitter did not follow RX completion")
        remote = self.pilot.sachem.tx.remote
        self._check_map("rx", 0x1400, remote.down_table)
        self._check_map("tx", 0x3800, remote.up_table)
        if boot:
            self.gains.load_booted(boot)
            self.feq.apply_booted(dsp, remote.eq, remote.down_table)
        else:
            self.gains.check(self.n.cpu)
            self.feq.apply(remote.eq, remote.down_table)
        down, up = remote.c_msg2["option"]
        device = self.pilot.sachem
        rx_config = remote.c_rates_ra[down - 1].framing("down", remote.mode)
        tx_config = remote.c_rates_ra[up - 1].framing("up", remote.mode)
        device.downstream = RuntimePath(self, "rx", rx_config, remote.coded, dsp)
        device.upstream = RuntimePath(self, "tx", tx_config, remote.coded, dsp)
        if self.pilot.native_indicators:
            self.statistics = RuntimeStatistics(self, self.pilot.statistics_period_ms, device.boot_medley)
            self.indicators = RuntimeIndicators(self.irq, self.statistics)
            device.downstream.interleaved_crc = self.indicators
            device.downstream.rx_superframe_done = self.statistics.superframe
            remote.maintenance.runtime_indicators = self.indicators
            if boot:
                boot.enable_eoc()
                remote.maintenance.runtime_eoc = boot
            else:
                remote.maintenance.eoc_endpoint.on_crc_command = self.statistics.crc_command
        device.upstream.corrections = self.gains.corrections(remote.up_table)
        if not boot:
            self.check(0xFFFFFFFF)

    def tx_done(self):
        """TX completion starts the final firmware timer."""
        pilot = self.pilot
        with self.services():
            self.irq.signal(0x168, 2, "TX completion")
            if pilot.deadline != pilot.elapsed + 50 or self.state != 6:
                raise RuntimeError("missing Nokia showtime timer")

    def finish(self):
        n, pilot = self.n, self.pilot
        if pilot.deadline != pilot.elapsed:
            raise RuntimeError("premature Nokia runtime entry")
        with self.services():
            pilot.deadline = None
            n._call(TIMER_TASK)
            n._call(MODEM_TASK, pilot.task)
        if self.state != 9 or n.cpu.mem_read(self.online + 0x34, 1)[0]:
            raise RuntimeError(f"Nokia did not complete showtime: {self.state}")
        pilot.dispatched.append("SHOWTIME")
        if pilot.native_indicators:
            self.statistics.start()
