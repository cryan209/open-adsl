// Execute a firmware JSR and its reflected CRC update once per input octet.
#include "dsp56kBase/logging.h"
#include "dsp56kEmu/dsp.h"
#include "dsp56kEmu/peripherals.h"
#include <cstdio>
#include <cstdint>
#include <cstring>
using namespace dsp56k;

static int update(DSP& cpu, unsigned call, unsigned entry, unsigned octet) {
    if (octet > 255) return 3;
    cpu.regs().x.var = octet;
    cpu.setPC(call);
    cpu.execInterpreter();
    for (unsigned i = 0; i < 20; ++i) {
        auto pc = cpu.getPC().toWord();
        if (pc < entry || pc >= entry+22) return 4;
        cpu.execInterpreter();
    }
    return cpu.getPC().toWord() == call+2 ? 0 : 5;
}

static void start_packet(DSP& cpu) {
    cpu.resetHW();
    // This interpreter stores a 56-bit accumulator left-aligned in 64 bits.
    cpu.regs().a.var = uint64_t(0xffff) << 32;
}

static bool reply(DSP& cpu) {
    return printf("FCS %04x\n", unsigned(cpu.regs().a.var >> 32 & 0xffff) ^ 0xffff) == 9
        && fflush(stdout) == 0;
}

int main(int argc, char** argv) {
    const bool stream = argc == 2 && strcmp(argv[1], "--stream") == 0;
    if (argc != 1 && !stream) return 1;
    if (stream) {
        // Keep interpreter diagnostics off the protocol stream.
        Logging::setLogFunc([](const std::string& message) {
            fprintf(stderr, "%s\n", message.c_str());
        });
    }
    static DefaultMemoryValidator validator;
    static Memory mem(validator, 0x20000, 0x20000, 0x20000);
    static PeripheralsNop x, y;
    static DSP cpu(mem, &x, &y);
    unsigned call, entry, word;
    if (scanf("%x%x", &call, &entry) != 2 || call >= 0xfffe || entry >= 0xffe0)
        return 1;
    for (unsigned i = 0; i < 24; ++i) {
        if (scanf("%x", &word) != 1 || word > 0xffffff) return 2;
        mem.set(MemArea_P, i < 2 ? call+i : entry+i-2, word);
    }
    unsigned octet;
    if (!stream) {
        start_packet(cpu);
        int scanned;
        while ((scanned = scanf("%x", &octet)) == 1) {
            if (int error = update(cpu, call, entry, octet)) return error;
        }
        if (scanned != EOF || ferror(stdin)) return 3;
        return reply(cpu) ? 0 : 6;
    }

    if (puts("READY 1") == EOF || fflush(stdout) != 0) return 6;
    unsigned size;
    int scanned;
    while ((scanned = scanf("%u", &size)) == 1) {
        if (size > 65535) return 3;
        start_packet(cpu);
        for (unsigned i = 0; i < size; ++i) {
            if (scanf("%x", &octet) != 1) return 3;
            if (int error = update(cpu, call, entry, octet)) return error;
        }
        if (!reply(cpu)) return 6;
    }
    return scanned == EOF && !ferror(stdin) ? 0 : 3;
}
