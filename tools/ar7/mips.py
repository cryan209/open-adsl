"""The MIPS32 processor of native/src/mips.rs, with its memory and devices."""
import ctypes

import dmt

DEVICE = ctypes.CFUNCTYPE(ctypes.c_uint32, *[ctypes.c_uint32] * 4)
STATUS, CAUSE, EPC, BADVADDR = 12, 13, 14, 8


class State(ctypes.Structure):
    _fields_ = [("r", ctypes.c_uint32 * 32), ("hi", ctypes.c_uint32), ("lo", ctypes.c_uint32),
                ("pc", ctypes.c_uint32), ("npc", ctypes.c_uint32), ("cp0", ctypes.c_uint32 * 32),
                ("lines", ctypes.c_uint32), ("waiting", ctypes.c_uint32), ("slot", ctypes.c_uint32),
                ("ratio", ctypes.c_uint32), ("cycles", ctypes.c_uint64), ("count_at", ctypes.c_uint64),
                ("stop_pc", ctypes.c_uint32), ("stopped", ctypes.c_uint32),
                ("exceptions", ctypes.c_uint64 * 32), ("last", ctypes.c_uint32 * 4),
                ("idle_pc", ctypes.c_uint32), ("idled", ctypes.c_uint32)]


def library():
    lib = dmt.native()
    if not lib or not hasattr(lib, "oa_mips_run"):
        raise RuntimeError("the router needs the native library: cargo build --release in native/")
    lib.oa_mips_new.argtypes, lib.oa_mips_new.restype = [DEVICE, ctypes.c_uint32], ctypes.c_void_p
    lib.oa_mips_free.argtypes, lib.oa_mips_free.restype = [ctypes.c_void_p], None
    lib.oa_mips_map.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32]
    lib.oa_mips_map.restype = None
    lib.oa_mips_run.argtypes, lib.oa_mips_run.restype = [ctypes.c_void_p, ctypes.c_uint64], ctypes.c_uint64
    return lib


class Mips:
    """`read(address, size)` and `write(address, size, value)` serve physical
    addresses that no `map` covers."""

    def __init__(self, pc, read, write):
        self.lib, self.memories, self.error = library(), {}, None

        def device(address, size, writing, value):
            try:
                if writing:
                    write(address, size, value)
                    return 0
                return read(address, size) & 0xFFFFFFFF
            except BaseException as error:      # ctypes would only print it.
                self.error = self.error or error
                self.state.stop_pc = self.state.pc
                return 0
        self.device = DEVICE(device)
        self.handle = self.lib.oa_mips_new(self.device, pc)
        self.state = State.from_address(self.handle)

    def map(self, address, memory, writable=True):
        """Give the CPU direct access to a bytearray of whole pages."""
        view = (ctypes.c_char * len(memory)).from_buffer(memory)
        self.lib.oa_mips_map(self.handle, address, ctypes.addressof(view), len(memory), writable)
        self.memories[address] = view

    def unmap(self, address):
        """Send accesses to a mapped memory to `read` and `write` again."""
        self.lib.oa_mips_map(self.handle, address, None, len(self.memories.pop(address)), 0)

    def run(self, cycles):
        """Run for `cycles` instructions, fewer if it reaches `stop_pc`."""
        self.lib.oa_mips_run(self.handle, self.state.cycles + cycles)
        if self.error:
            raise self.error

    def __del__(self):
        if getattr(self, "handle", None):
            self.lib.oa_mips_free(self.handle)
            self.handle = None
