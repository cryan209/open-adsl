"""Single active pilot timer on the 2230 slot 1 firmware."""
from struct import unpack

from gdmt_training import N

from .ghs import RETURN
from .training_monitor import NativePilotMonitor

POOL_INIT = 0x6FA4
TIMER_TASK = 0x703C
MODEM_TASK = 0x14A70
RECEIVE = 0x3423C
PILOT_CALLBACK = 0x31334
CREATE, ARM, WAIT, SEND = 0x341DA, 0x341FA, 0x341C6, 0x34224
RECEIVER_SERVICES = (0xE194, 0xE2AC)


class TimedPilot(NativePilotMonitor):
    """Hold the bench in quiet until the guest stops rearming its pilot timer."""

    execute_timers = True

    def __init__(self, native):
        from unicorn import UC_HOOK_CODE

        super().__init__(native)
        self.elapsed = 0
        self.expiries = []
        self.dispatched = []
        self.deadline = self.signal = self.message = None
        self.handles = set()
        # The timer owner and modem task share the same queue number.
        self.task = native._alloc(0x31C)
        self.queue = self.task + 8
        itf = native._r32(self.training + 4)
        native._w32(itf + 0xA8, self.queue)
        native._w32(self.queue, 1)
        native._w32(self.task + 0x318, itf)
        # Enable dispatch on the checkpoint's active modem.
        native.cpu.mem_write(native._r32(itf + 8) + 0x301, b"\x01")
        for address in (CREATE, ARM, WAIT, SEND, RECEIVE, PILOT_CALLBACK, *RECEIVER_SERVICES):
            native.cpu.hook_add(UC_HOOK_CODE, self._service_timer, begin=address, end=address)
        native._call(POOL_INIT)

    def _service_timer(self, cpu, address, _size, _user):
        n, arm = self.native, self.native.arm
        a, b, c, d = (cpu.reg_read(reg) for reg in
                      (arm.UC_ARM_REG_R0, arm.UC_ARM_REG_R1, arm.UC_ARM_REG_R2, arm.UC_ARM_REG_R3))
        if address == PILOT_CALLBACK:
            if a != self.training:
                raise RuntimeError("unexpected Nokia pilot callback owner")
            self.expiries.append((self.elapsed, address | 1))
            return  # observe the actual call and let the guest execute it
        if address == CREATE:
            handle = len(self.handles) + 1
            self.handles.add(handle)
            n._return(handle)
        elif address == ARM:
            if self.deadline is not None or a not in self.handles or not b or c:
                raise RuntimeError("expected a single Nokia one-shot timer")
            self.deadline, self.signal = self.elapsed + b, d
            n._return(0)
        elif address == WAIT:
            if self.signal is None:
                # Task blocks again after releasing its one-shot pool slot.
                cpu.reg_write(arm.UC_ARM_REG_PC, RETURN | 1)
            else:
                n._return(self.signal)
                self.signal = None
        elif address == SEND:
            if a != n._r32(self.queue) or c != 16 or self.message is not None:
                raise RuntimeError("unexpected Nokia timer queue send")
            self.message = bytes(cpu.mem_read(b, c))
            n._return(0)
        elif address == RECEIVE:
            if a != n._r32(self.queue) or c != 16:
                raise RuntimeError("unexpected Nokia modem queue receive")
            if self.message is None:
                cpu.reg_write(arm.UC_ARM_REG_PC, RETURN | 1)
            else:
                cpu.mem_write(b, self.message)
                self.message = None
                n._return(0)
        else:
            self.next_services.append(address)
            n._return(0)

    def advance_quiet(self):
        """Advance one symbol and return true when the monitor releases quiet."""
        if self.deadline is None:
            raise RuntimeError("no pending pilot timer")
        self.samples_seen += N
        if self.boot_receiver is not None:
            self.boot_receiver.quiet_periods += 1
            if not self.boot_receiver.advance_grid():
                return False
        self.elapsed += 1  # Standalone checkpoints assume one tick per symbol.
        if self.elapsed < self.deadline:
            return False
        self.deadline = None
        n = self.native
        n._call(TIMER_TASK, instruction_limit=10000)
        if self.message is None:
            raise RuntimeError("Nokia timer task did not post an event")
        kind, _, handle, event = unpack("<4I", self.message)
        if kind != 1 or handle != n._r32(self.training + 0x18) or event != n._r32(self.training + 0x1C):
            raise RuntimeError("unexpected Nokia timer event")
        before = len(self.expiries)
        n._call(MODEM_TASK, self.task, instruction_limit=10000)
        if self.message is not None or len(self.expiries) != before + 1:
            raise RuntimeError("Nokia modem task failed to dispatch the pilot event")
        active = bool(n.cpu.mem_read(self.training + 0x20, 1)[0])
        if active != (self.deadline is not None):
            raise RuntimeError("Nokia pilot state disagrees with timer rearm")
        if self.boot_receiver is not None and not active and not self.boot_receiver.quiet_complete():
            raise RuntimeError("booted receiver did not release the pilot timer")
        if not active and hasattr(self, "supervisor"):
            self.supervisor.advance(1)
        return not active
