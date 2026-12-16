#include "dsp56kEmu/dsp.h"
#include "dsp56kEmu/externalbusdevice.h"
#include "dsp56kEmu/peripherals.h"
#include <array>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <set>
#include <utility>
using namespace dsp56k;

// These external registers are only zero-initialized latches. Their hardware
// functions and power-on values are unknown. Stop at any other external address.
class BootBus final : public IExternalBusDevice {
public:
    explicit BootBus(Memory& memory) : memory(memory) {}

    DSP* cpu = nullptr;
    unsigned step = 0;
    bool unsupported = false, probeTransfer = false, probePacked = false, probeFffd = false;
    bool probeFff8 = false, probeFff0Clear = false, probeFff0Memory = false, probeXControl = false, probeYCommand = false, probeYReady = false, probeYReconfigure = false, probeYRxEvent = false;
    bool probeSymbolLatches = false;
    unsigned counterFixture = 0, counterReads = 0;
    bool counterArmed = false, probeLineCounters = false;
    unsigned lineCounterReads = 0;
    unsigned fffdCount = 0, fffdUploadCount = 0;
    bool countSampleUsed = false;
    unsigned yBlocks = 0;
    unsigned accesses = 0;

    TWord read(TWord addr) override { return read(MemArea_X, addr); }
    void write(TWord addr, TWord value) override { write(MemArea_X, addr, value); }

    TWord read(EMemArea area, TWord addr) override {
        if (unsupported) return 0;
        finishYPort();
        if (area == MemArea_Y && addr == 0xfffd17 && fffdWrites == fffdSize && fffdControls == 2) {
            const auto pc = cpu->getCurrentInstructionPC();
            if (fffdCount && !countSampleUsed) {
                countSampleUsed = true;
                firstCountPC = pc;
                ++accesses;
                printf("COUNT-PROBE step=%u pc=%06x R Y:fffd17 = %06x (one-shot)\n", step, pc, fffdCount);
                logTable("before");
                return fffdCount;
            }
            if (fffdUploadCount && countSampleUsed && !uploadSampleUsed && pc == firstCountPC + 3) {
                uploadSampleUsed = true;
                ++accesses;
                printf("UPLOAD-PROBE step=%u pc=%06x R Y:fffd17 = %06x (one-shot)\n", step, pc, fffdUploadCount);
                logTable("before-upload");
                return fffdUploadCount;
            }
        }
        TWord value = 0;
        if (area == MemArea_X && readCounters(addr, value)) return value;
        if (area == MemArea_Y && probeLineCounters && counterReads == 6
            && lineCounterReads < 2 && addr == 0xfffc30 + lineCounterReads) {
            value = 7 + 4 * lineCounterReads++;
            ++accesses;
            printf("RX-LINE-COUNT step=%u pc=%06x Y:%06x = %06x (fixture)\n",
                   step, cpu->getCurrentInstructionPC(), addr, value);
            return value;
        }
        if (area == MemArea_Y && symbolLatch(addr, 'R', value)) return value;
        if (area == MemArea_Y && accessFff0(addr, 'R', value)) return value;
        if (area == MemArea_Y && takeFff8(addr, 'R', value)) return value;
        auto reg = find(area, addr, 'R');
        if (!reg) return 0;
        if (!reg->read) log('R', addr, reg->value);
        reg->read = true;
        return reg->value;
    }

    void write(EMemArea area, TWord addr, TWord value) override {
        if (unsupported) return;
        finishYPort();
        if (area == MemArea_Y && symbolLatch(addr, 'W', value)) return;
        if (area == MemArea_Y && takeYReconfigure(addr, value)) return;
        if (area == MemArea_Y && value == 0 && isYInit(addr)) {
            ++accesses;
            printf("PROBE step=%u pc=%06x W Y:%06x = 000000\n", step, cpu->getCurrentInstructionPC(), addr);
            return;
        }
        if (area == MemArea_Y && (takeTransferWord(addr, value) || takePackedWord(addr, value)
                                  || takeFffdWrite(addr, value) || takeFff8(addr, 'W', value)
                                  || takeFff0Clear(addr, value) || accessFff0(addr, 'W', value))) return;
        if (area == MemArea_Y && addr == 0xfff904 && value == 0x13
            && probeYCommand && xControl[0x7f].written && !y904Written) {
            y904Written = true;
            ++accesses;
            printf("Y-COMMAND step=%u pc=%06x W Y:fff904 = 000013 (no side effects)\n",
                   step, cpu->getCurrentInstructionPC());
            return;
        }
        if (area == MemArea_Y && readyReported && value == 2
            && ((yFollowWrites == 0 && addr == 0xfff900)
                || (yFollowWrites == 1 && addr == 0xfff904))) {
            if (!yFollowWrites)
                printf("Y-STREAM-DONE words=%u first=%06x last=%06x nonzero=%u\n",
                       yReadyWords, yReadyFirst, yReadyLast, yReadyNonzero);
            ++yFollowWrites;
            ++accesses;
            printf("Y-FOLLOW step=%u pc=%06x W Y:%06x = 000002 (no side effects)\n",
                   step, cpu->getCurrentInstructionPC(), addr);
            return;
        }
        auto reg = find(area, addr, 'W', value);
        if (!reg) return;
        if (!reg->written || reg->value != value) log('W', addr, value);
        reg->value = value;
        reg->written = true;
    }

    bool readyPending() const {
        return readyAt != 0 && step < readyAt && lastReadyRead == step;
    }

    bool rxEventPending() const { return rxReadyAt && step <= rxReadyAt; }

    bool rxEventObserved() const { return rxReported; }

    TWord readOnChipY(TWord addr) {
        if (probeYRxEvent && addr == 0xffffee) {
            if (!rxReadyAt || step < rxReadyAt || rxAcknowledged) return 0;
            if (!rxReported) {
                rxReported = true;
                printf("Y-RX-READY step=%u pc=%06x R Y:ffffee = 800000 (synthetic receive event)\n",
                       step, cpu->getCurrentInstructionPC());
            }
            return 0x800000;
        }
        if (probeYRxEvent && addr == 0xffffef) return rxControl;
        if (probeYRxEvent && addr == 0xfffff7) return rxServiceControl;
        if (!probeYReady) return 0;
        if (addr == 0xffffcf) return yControl;
        if (addr != 0xffffce || !readyAt || readyReported) return 0;
        lastReadyRead = step;
        if (step < readyAt) return 0;
        if (!readyReported) {
            readyReported = true;
            printf("Y-READY step=%u pc=%06x R Y:ffffce = 800000 (synthetic completion)\n",
                   step, cpu->getCurrentInstructionPC());
        }
        return 0x800000;
    }

    void traceOnChipY(TWord addr, TWord value) {
        if (probeYRxEvent) {
            if (addr == 0xffffef) rxControl = value;
            if (addr == 0xfffff7) rxServiceControl = value;
            // The receive-vector handler writes this mask to the status port.
            // Treat it as an acknowledgement, not a source of readiness.
            if (addr == 0xffffee && (value & 0x800000) && rxReadyAt && step >= rxReadyAt)
                rxAcknowledged = true;
            if (addr == 0xfffff6 && value == 0x040000 && yReconfigureWrites == yReconfigureSize
                && (rxControl & 2) && (rxServiceControl & 0x1800) == 0x1800 && !rxReadyAt) {
                rxReadyAt = step + 48;
                printf("Y-RX-ARM step=%u pc=%06x W Y:fffff6 = 040000 (event at step %u)\n",
                       step, cpu->getCurrentInstructionPC(), rxReadyAt);
            }
        }
        if (probeYReady && readyReported && !yFollowWrites && addr == 0xffffcc) {
            if (yReadyWords++ == 0) yReadyFirst = value;
            yReadyLast = value;
            yReadyNonzero += value != 0;
            if (probeYReconfigure)
                printf("Y-STREAM step=%u pc=%06x word=%u value=%06x\n",
                       step, cpu->getCurrentInstructionPC(), yReadyWords, value);
        }
        if (probeYReady && addr == 0xffffcf) {
            if (y904Written && !readyAt && !(yControl & 2) && (value & 2)) {
                readyAt = step + 8;
                printf("Y-START step=%u pc=%06x W Y:ffffcf = %06x (completion at step %u)\n",
                       step, cpu->getCurrentInstructionPC(), value, readyAt);
            }
            yControl = value;
        }
        if (fff8Ops && addr == 0xfffffd) {
            finishYPort();
            yPortActive = true;
            printf("Y-PORT step=%u pc=%06x W Y:fffffd = %06x (stub)\n",
                   step, cpu->getCurrentInstructionPC(), value);
        } else if (yPortActive && addr == 0xfffffc) {
            if (yPortWords == 0) yPortFirst = value;
            else if (value != yPortLast) ++yPortChanges;
            yPortLast = value;
            if (++yPortWords <= 4)
                printf("Y-PORT step=%u pc=%06x W Y:fffffc = %06x (stub)\n",
                       step, cpu->getCurrentInstructionPC(), value);
        }
        if (uploadSampleUsed && (addr == 0xffffc4 || addr == 0xffffc5 || addr == 0xffffc7)) {
            if (addr == 0xffffc7 && value == 0x400008) uploadFinished = true;
            printf("UPLOAD step=%u pc=%06x W Y:%06x = %06x (stub)\n",
                   step, cpu->getCurrentInstructionPC(), addr, value);
            return;
        }
        if (!fffdWrites || addr != 0xffffc5) return;
        if ((fffdControls == 0 && value == 0x100000) || (fffdControls == 1 && value == 0x103800))
            ++fffdControls;
        else fffdControls = 3; // A different sequence cannot arm the sample.
        printf("FFFD step=%u pc=%06x W Y:ffffc5 = %06x (stub)\n",
               step, cpu->getCurrentInstructionPC(), value);
    }

    void finishYPort() {
        if (!yPortActive) return;
        printf("Y-PORT-DONE words=%u", yPortWords);
        if (yPortWords)
            printf(" first=%06x last=%06x changes=%u", yPortFirst, yPortLast, yPortChanges);
        puts("");
        yPortActive = false;
        yPortWords = yPortChanges = 0;
    }

    void logTable(const char* phase) const {
        printf("TABLE %s X:000200", phase);
        for (unsigned i = 0; i <= fffdCount; ++i)
            printf(" %06x", memory.get(MemArea_X, 0x200 + i));
        puts("");
    }

private:
    Memory& memory;
    TWord firstCountPC = 0xffffff;
    bool uploadSampleUsed = false, uploadFinished = false;
    bool yPortActive = false;
    unsigned yPortWords = 0, yPortChanges = 0;
    TWord yPortFirst = 0, yPortLast = 0;
    unsigned fff8Ops = 0, fff0Cleared = 0;
    TWord fff828 = 0;
    struct Latch { TWord value = 0; bool read = false, written = false; };
    Latch latches[2], xControl[0x80], symbolRegisters[4];
    bool readCounters(TWord addr, TWord& value) {
        constexpr TWord addresses[] = {0xfff863, 0xfff864, 0xfff84c, 0xfff84d, 0xfff84e, 0xfff84f};
        constexpr TWord samples[][6] = {{1, 63, 0, 2, 3, 4}, {65, 127, 64, 66, 67, 68}};
        if (!counterFixture || !counterArmed || counterReads >= std::size(addresses)
            || addr != addresses[counterReads]) return false;
        value = samples[counterFixture - 1][counterReads];
        const TWord prior = memory.get(MemArea_Y, 0x1eef + counterReads);
        ++counterReads;
        ++accesses;
        printf("RX-COUNT step=%u pc=%06x X:%06x = %06x prior=%06x (fixture)\n",
               step, cpu->getCurrentInstructionPC(), addr, value, prior);
        return true;
    }
    bool symbolLatch(TWord addr, char op, TWord& value) {
        if (!probeSymbolLatches || yReconfigureWrites != yReconfigureSize || !rxReported)
            return false;
        if (addr != 0xfffa05 && (addr < 0xfffa0a || addr > 0xfffa0c)) return false;
        auto& reg = symbolRegisters[addr == 0xfffa05 ? 3 : addr - 0xfffa0a];
        if (op == 'R') {
            if (!reg.written) return false;
            value = reg.value;
        } else {
            reg.value = value;
            reg.written = true;
        }
        ++accesses;
        printf("LINE-REG step=%u pc=%06x %c Y:%06x = %06x (latch)\n",
               step, cpu->getCurrentInstructionPC(), op, addr, value);
        return true;
    }
    bool y904Written = false, readyReported = false;
    TWord yControl = 0;
    unsigned readyAt = 0, lastReadyRead = 0, yFollowWrites = 0, yReadyWords = 0;
    static constexpr unsigned yReconfigureSize = 10;
    TWord rxControl = 0, rxServiceControl = 0;
    unsigned rxReadyAt = 0;
    bool rxReported = false, rxAcknowledged = false;
    unsigned yReadyNonzero = 0, yReconfigureWrites = 0;
    // The initial post-stream setup contains two literal writes, four derived
    // values, three clears and a final literal. No read or interrupt semantics
    // are inferred here, and later uses of these addresses remain unsupported.
    bool takeYReconfigure(TWord addr, TWord value) {
        constexpr int derived = -1;
        constexpr std::pair<TWord, int> sequence[] = {
            {0xfffc02, 0x008a0a}, {0xfffc03, 0x00bbaa},
            {0xfffc04, derived}, {0xfffc06, derived}, {0xfffc08, derived},
            {0xfffc1a, derived}, {0xfffc0a, 0}, {0xfffc0c, 0}, {0xfffc0e, 0},
            {0xfffc01, 0x12e12e},
        };
        static_assert(std::size(sequence) == yReconfigureSize);
        if (!probeYReconfigure || yFollowWrites != 2 || yReadyWords != 320
            || yReconfigureWrites >= std::size(sequence)) return false;
        const auto [expectedAddr, expectedValue] = sequence[yReconfigureWrites];
        if (addr != expectedAddr || (expectedValue != derived && value != static_cast<TWord>(expectedValue)))
            return false;
        ++yReconfigureWrites;
        ++accesses;
        printf("Y-RECONFIG step=%u pc=%06x W Y:%06x = %06x (no side effects)\n",
               step, cpu->getCurrentInstructionPC(), addr, value);
        return true;
    }
    TWord yReadyFirst = 0, yReadyLast = 0;
    static constexpr unsigned transferSize = 24, packedSize = 5, fffdSize = 15, fff8Size = 62;
    static constexpr unsigned fff0ClearSize = 0x700;
    unsigned transferWords = 0, packedWords = 0, fffdWrites = 0, fffdControls = 0;

    // The firmware explicitly clears this window before using it. Model only
    // that observed extent, and only after the full ordered clear. Storage
    // is a hypothesis; anything outside the window still stops the trace.
    std::array<TWord, fff0ClearSize> fff0Memory{};
    bool accessFff0(TWord addr, char op, TWord& value) {
        if (!probeFff0Memory || fff0Cleared != fff0ClearSize
            || addr < 0xfff000 || addr >= 0xfff000 + fff0ClearSize) return false;
        auto& cell = fff0Memory[addr - 0xfff000];
        if (op == 'W') cell = value;
        else value = cell;
        ++accesses;
        printf("FFF0-MEM step=%u pc=%06x %c Y:%06x = %06x\n",
               step, cpu->getCurrentInstructionPC(), op, addr, value);
        return true;
    }

    bool takeFff0Clear(TWord addr, TWord value) {
        if (!probeFff0Clear || fff8Ops != fff8Size || fff0Cleared >= fff0ClearSize
                || addr != 0xfff000u + fff0Cleared || value != 0) return false;
        ++fff0Cleared;
        ++accesses;
        if (fff0Cleared == fff0ClearSize)
            printf("FFF0-CLEAR step=%u pc=%06x Y:fff000-%06x words=%u\n",
                   step, cpu->getCurrentInstructionPC(), addr, fff0Cleared);
        return true;
    }

    bool takeFff8(TWord addr, char op, TWord& value) {
        // 0xa8 tags the sole read: replay the most
        // recent Y:fff828 write just there, not an arbitrary MMIO read.
        static constexpr unsigned seq[] = {
            0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x1a, 0x1b, 0x06, 0x07,
            0x40, 0x30, 0x41, 0x31, 0x42, 0x32, 0x43, 0x33, 0x34, 0x35,
            0x36, 0x37, 0x44, 0x45, 0x46, 0x47, 0x48, 0x38, 0x20, 0x10,
            0x21, 0x11, 0x22, 0x12, 0x13, 0x14, 0x15, 0x16, 0x23, 0x24,
            0x25, 0x26, 0x27, 0x17, 0x28, 0x18, 0x1c, 0x08, 0x09, 0x0a,
            0x0b, 0xa8, 0x28, 0x0c, 0x0d, 0x0e, 0x0f, 0x19, 0x1e, 0x1f, 0x1d, 0x19,
        };
        static_assert(sizeof(seq) / sizeof(seq[0]) == fff8Size);
        if (!probeFff8 || !uploadFinished || fff8Ops >= fff8Size) return false;
        auto item = seq[fff8Ops];
        if (addr != 0xfff800u + (item & 0x7f) || op != (item & 0x80 ? 'R' : 'W')) return false;
        if (addr == 0xfff828) {
            if (op == 'W') fff828 = value;
            else value = fff828;
        }
        ++fff8Ops;
        ++accesses;
        printf("FFF8 step=%u pc=%06x %c Y:%06x = %06x%s\n",
               step, cpu->getCurrentInstructionPC(), op, addr, value, op == 'R' ? " (latch)" : "");
        return true;
    }

    bool takeFffdWrite(TWord addr, TWord value) {
        static constexpr unsigned offsets[] = {
            0x00, 0x02, 0x04, 0x05, 0x06, 0x07, 0x09, 0x08,
            0x10, 0x11, 0x14, 0x15, 0x16, 0x17, 0x18,
        };
        static_assert(sizeof(offsets) / sizeof(offsets[0]) == fffdSize);
        if (!probeFffd || packedWords != packedSize || fffdWrites >= fffdSize
                || addr != 0xfffd00u + offsets[fffdWrites]) return false;
        ++fffdWrites;
        ++accesses;
        printf("FFFD step=%u pc=%06x W Y:%06x = %06x\n", step, cpu->getCurrentInstructionPC(), addr, value);
        return true;
    }

    bool takePackedWord(TWord addr, TWord value) {
        if (!probePacked || transferWords != transferSize || packedWords >= packedSize
                || addr != 0xfffa00u + packedWords) return false;
        ++packedWords;
        ++accesses;
        printf("PACKED step=%u pc=%06x W Y:%06x = %06x (hi=%03x lo=%03x)\n",
               step, cpu->getCurrentInstructionPC(), addr, value, value >> 12, value & 0xfff);
        return true;
    }

    bool takeTransferWord(TWord addr, TWord value) {
        // One ordered pass through the observed destinations. No reads,
        // repeats or guessed state changes. REP hides the middle writes
        // from the outer instruction trace, but they still hit this hook.
        if (!probeTransfer || transferWords >= transferSize) return false;
        auto expected = transferWords < 7 ? 0xfffa06 + transferWords : 0xfffa0f + transferWords - 7;
        if (addr != expected) return false;
        if (addr >= 0xfffa0a && addr <= 0xfffa0c) {
            auto& reg = symbolRegisters[addr - 0xfffa0a];
            reg.value = value;
            reg.written = true;
        }
        ++transferWords;
        ++accesses;
        printf("TRANSFER step=%u pc=%06x W Y:%06x = %06x\n", step, cpu->getCurrentInstructionPC(), addr, value);
        return true;
    }

    bool isYInit(TWord addr) const {
        // Only the observed zero writes; no reads, nonzero writes or holes.
        if (yBlocks >= 1 && (addr >> 8) == 0xfffb) {
            auto offset = addr & 0xff;
            return (offset >= 0x01 && offset <= 0x0d)
                || (offset >= 0x10 && offset <= 0x14)
                || (offset >= 0x16 && offset <= 0x2a)
                || (offset >= 0x2c && offset <= 0x2f);
        }
        if (yBlocks >= 2 && (addr >> 8) == 0xfffc) {
            auto offset = addr & 0xff;
            return (offset >= 0x01 && offset <= 0x0f)
                || offset == 0x11 || offset == 0x12
                || (offset >= 0x19 && offset <= 0x1b)
                || (offset >= 0x32 && offset <= 0x39)
                || (offset >= 0x3b && offset <= 0x3d)
                || (offset >= 0x50 && offset <= 0x5a)
                || (offset >= 0x5c && offset <= 0x6f);
        }
        return false;
    }

    Latch* find(EMemArea area, TWord addr, char op, TWord value = 0) {
        ++accesses;
        if (area == MemArea_X && addr >= 0xfff70c && addr <= 0xfff70d)
            return &latches[addr - 0xfff70c];
        // Guest initialization writes in this X-space window are separate
        // from Y-space configuration. Do not supply any reads or ready bits.
        if (area == MemArea_X && addr >= 0xfff800 && addr < 0xfff880
            && probeXControl && fff0Cleared == fff0ClearSize && op == 'W')
            return &xControl[addr - 0xfff800];
        printf("STOP step=%u pc=%06x unsupported external %c %c:%06x",
               step, cpu->getCurrentInstructionPC(), op, area == MemArea_X ? 'X' : 'Y', addr);
        if (op == 'W') printf(" = %06x", value);
        puts("");
        unsupported = true;
        cpu->terminate(); // Also break out of nested DO/REP dispatches.
        return nullptr;
    }

    void log(char op, TWord addr, TWord value) const {
        printf("BUS step=%u pc=%06x %c X:%06x = %06x\n", step, cpu->getCurrentInstructionPC(), op, addr, value);
    }
};

// Preserve Nop behavior unless an explicit Xenos probe is selected. A probe
// pulses ready only for the observed command prefix, never for an arbitrary read.
class TraceX final : public PeripheralsNop {
public:
    const BootBus* bus = nullptr;
    unsigned readyLimit = 0, pollReads = 0;
    bool unknownAfterReady = false;
    TWord pollPC = 0xffffff;
    static constexpr unsigned tableSize() { return sizeof(commands) / sizeof(commands[0]); }

private:
    static constexpr TWord commandPC = 0x000a97, pollAddress = 0xffffbb, readyPC = 0x000a9b;
    static constexpr TWord commands[] = { // Xenos OT Y:2324–233b, even addresses.
        0x000700, 0x200b00, 0x008900, 0x107100, 0x120d00, 0x000d00,
        0x400f00, 0x000300, 0x008700, 0x000b00, 0x400500, 0x0c0300,
    };
    bool armed = false;
    unsigned pulses = 0;

    TWord read(TWord addr, Instruction) override {
        if (!bus) return 0;
        const auto pc = getDSP().getCurrentInstructionPC();
        if (pulses && !(armed && pc == readyPC && addr == pollAddress)) {
            if (!unknownAfterReady) {
                printf("STOP step=%u pc=%06x unsupported on-chip R X:%06x after ready pulse\n",
                       bus->step, pc, addr);
                unknownAfterReady = true;
                getDSP().terminate();
            }
            return 0;
        }
        if (addr == pollAddress) {
            if (pc != pollPC) {
                pollPC = pc;
                pollReads = 0;
            }
            ++pollReads;
            if (armed && pc == readyPC && pollReads == 3) {
                printf("READY-PROBE step=%u pc=%06x R X:ffffbb = 000010 (one-shot)\n", bus->step, pc);
                armed = false;
                ++pulses;
                return 0x10;
            }
            if (pollReads <= 3)
                printf("IO step=%u pc=%06x R X:ffffbb = 000000 (stub)\n", bus->step, pc);
        }
        return 0;
    }

    void write(TWord addr, TWord value) override {
        if (!bus) return;
        auto pc = getDSP().getCurrentInstructionPC();
        if (addr == 0xffffba) {
            armed = pc == commandPC && pulses < readyLimit && value == commands[pulses];
            if (armed) pollReads = 0;
        }
        if (addr == 0xffffba || addr == pollAddress || pulses)
            printf("IO step=%u pc=%06x W X:%06x = %06x (stub)\n", bus->step, pc, addr, value);
    }
};

// Observe FFFD setup and upload writes without changing the on-chip stub.
class TraceY final : public PeripheralsNop {
public:
    BootBus* bus = nullptr;

private:
    TWord read(TWord addr, Instruction) override {
        return bus ? bus->readOnChipY(addr) : 0;
    }

    void write(TWord addr, TWord value) override {
        if (bus) bus->traceOnChipY(addr, value);
    }
};

int main(int argc, char** argv) {
    unsigned steps = 126;
    unsigned yBlocks = 0;
    bool probeTransfer = false, probePacked = false, probeFffd = false;
    bool probeFff8 = false, probeFff0Clear = false, probeFff0Memory = false, probeXControl = false, probeYCommand = false, probeYReady = false, probeYReconfigure = false, probeYRxEvent = false;
    bool probeFirstSymbol = false, probeSymbolLatches = false, probeRxMailbox = false;
    unsigned activationTicks = 0;
    unsigned counterFixture = 0;
    bool probeLineCounters = false;
    unsigned readyLimit = 0, fffdCount = 0, fffdUploadCount = 0;
    if (argc >= 4) {
        if (strcmp(argv[3], "--probe-y-zero") == 0) yBlocks = 1;
        if (strcmp(argv[3], "--probe-y-zero=both") == 0) yBlocks = 2;
    }
    constexpr char countPrefix[] = "--probe-fffd-count=", uploadPrefix[] = "--probe-fffd-upload-count=";
    auto parseCount = [](const char* arg, unsigned min) -> unsigned {
        char* end;
        auto n = strtoul(arg, &end, 10);
        return n >= min && n <= 16 && !*end ? static_cast<unsigned>(n) : 0;
    };
    bool validProbes = argc <= 4 || yBlocks == 2;
    for (int i = 4; validProbes && i < argc; ++i) {
        if (!probeTransfer && strcmp(argv[i], "--probe-transfer") == 0) probeTransfer = true;
        else if (!probePacked && strcmp(argv[i], "--probe-packed") == 0) probePacked = true;
        else if (!probeFffd && strcmp(argv[i], "--probe-fffd") == 0) probeFffd = true;
        else if (!probeFff8 && strcmp(argv[i], "--probe-fff8") == 0) probeFff8 = true;
        else if (!probeFff0Clear && strcmp(argv[i], "--probe-fff0-clear") == 0) probeFff0Clear = true;
        else if (!probeFff0Memory && strcmp(argv[i], "--probe-fff0-memory") == 0) probeFff0Memory = true;
        else if (!probeXControl && strcmp(argv[i], "--probe-x-control") == 0) probeXControl = true;
        else if (!probeYCommand && strcmp(argv[i], "--probe-y-command") == 0) probeYCommand = true;
        else if (!probeYReady && strcmp(argv[i], "--probe-y-ready") == 0) probeYReady = true;
        else if (!probeYReconfigure && strcmp(argv[i], "--probe-y-reconfigure") == 0) probeYReconfigure = true;
        else if (!probeYRxEvent && strcmp(argv[i], "--probe-y-rx-event") == 0) probeYRxEvent = true;
        else if (!probeFirstSymbol && strcmp(argv[i], "--probe-first-symbol") == 0) probeFirstSymbol = true;
        else if (!probeSymbolLatches && strcmp(argv[i], "--probe-symbol-latches") == 0) probeSymbolLatches = true;
        else if (!probeRxMailbox && strcmp(argv[i], "--probe-rx-mailbox") == 0) probeRxMailbox = true;
        else if (!counterFixture && strcmp(argv[i], "--probe-rx-counters=low") == 0) counterFixture = 1;
        else if (!counterFixture && strcmp(argv[i], "--probe-rx-counters=high") == 0) counterFixture = 2;
        else if (!probeLineCounters && strcmp(argv[i], "--probe-rx-line-counters") == 0) probeLineCounters = true;
        else if (!activationTicks && strcmp(argv[i], "--probe-activation-clock") == 0) activationTicks = 1300;
        else if (!fffdCount && strncmp(argv[i], countPrefix, sizeof(countPrefix) - 1) == 0) {
            fffdCount = parseCount(argv[i] + sizeof(countPrefix) - 1, 1);
            validProbes = fffdCount != 0;
        } else if (!fffdUploadCount && strncmp(argv[i], uploadPrefix, sizeof(uploadPrefix) - 1) == 0) {
            fffdUploadCount = parseCount(argv[i] + sizeof(uploadPrefix) - 1, 2);
            validProbes = fffdUploadCount != 0;
        } else if (!readyLimit && strcmp(argv[i], "--probe-xenos-ready-once") == 0) readyLimit = 1;
        else if (!readyLimit && strcmp(argv[i], "--probe-xenos-ready-table") == 0) readyLimit = TraceX::tableSize();
        else validProbes = false;
    }
    if ((probePacked && !probeTransfer) || (probeFffd && !probePacked)
            || (fffdCount && !probeFffd) || fffdUploadCount > fffdCount
            || (probeFff8 && !fffdUploadCount) || (probeFff0Clear && !probeFff8) || (probeFff0Memory && !probeFff0Clear) || (probeXControl && !probeFff0Memory) || (probeYCommand && !probeXControl) || (probeYReady && !probeYCommand) || (probeYReconfigure && !probeYReady) || (probeYRxEvent && !probeYReconfigure) || (probeFirstSymbol && !probeYRxEvent) || (probeSymbolLatches && !probeFirstSymbol) || (probeRxMailbox && !probeSymbolLatches) || (counterFixture && !probeRxMailbox) || (probeLineCounters && !counterFixture) || (activationTicks && !probeLineCounters)) validProbes = false;
    bool boot = (argc == 3 || (yBlocks && validProbes)) && strcmp(argv[1], "--boot") == 0;
    if (boot) {
        char* end;
        auto count = strtoul(argv[2], &end, 10);
        if (count < 127 || count > 1000000 || *end) boot = false;
        else steps = static_cast<unsigned>(count);
    }
    if (argc != 1 && !boot) {
        fprintf(stderr, "usage: metaTrace [--boot STEPS [--probe-y-zero[=both]] [PROBES]] < image.map\n"
                        "       STEPS must be in 127..1000000; probes require =both\n"
                        "       --probe-transfer [--probe-packed [--probe-fffd [--probe-fffd-count=1..16]]]\n"
                        "       --probe-fffd-upload-count=2..first [--probe-fff8 [--probe-fff0-clear [--probe-fff0-memory [--probe-x-control [--probe-y-command [--probe-y-ready]]]]]]\n"
                        "       --probe-y-reconfigure requires --probe-y-ready\n"
                        "       --probe-y-rx-event requires --probe-y-reconfigure\n"
                        "       --probe-first-symbol requires --probe-y-rx-event\n"
                        "       --probe-symbol-latches requires --probe-first-symbol\n"
                        "       --probe-rx-mailbox requires --probe-symbol-latches\n"
                        "       --probe-rx-counters=low|high requires --probe-rx-mailbox\n"
                        "       --probe-rx-line-counters requires --probe-rx-counters\n"
                        "       --probe-activation-clock requires --probe-rx-line-counters\n"
                        "       plus at most one of\n"
                        "       --probe-xenos-ready-once or --probe-xenos-ready-table\n");
        return 1;
    }
    static DefaultMemoryValidator validator;
    static Memory mem(validator, 0x20000, 0x20000, 0x20000);
    static TraceX x;
    static TraceY y;
    static BootBus bus(mem);
    static DSP cpu(mem, &x, &y);
    const EMemArea spaces[] = {MemArea_P, MemArea_X, MemArea_Y};
    std::set<unsigned> program;
    unsigned a, v;
    int scanned;
    while ((scanned = scanf("%x%x", &a, &v)) == 2) {
        if (a >> 22 >= 3 || (a & 0x3fffff) >= 0x20000 || v > 0xffffff) return 1;
        if (a < 0x20000) program.insert(a);
        mem.set(spaces[a >> 22], a & 0x3fffff, v);
    }
    if (scanned != EOF || ferror(stdin)) return 1;
    if (boot) {
        bus.yBlocks = yBlocks;
        bus.probeTransfer = probeTransfer;
        bus.probePacked = probePacked;
        bus.probeFffd = probeFffd;
        bus.probeFff8 = probeFff8;
        bus.probeFff0Clear = probeFff0Clear;
        bus.probeFff0Memory = probeFff0Memory;
        bus.probeXControl = probeXControl;
        bus.probeYCommand = probeYCommand;
        bus.probeYReady = probeYReady;
        bus.probeYReconfigure = probeYReconfigure;
        bus.probeYRxEvent = probeYRxEvent;
        bus.probeSymbolLatches = probeSymbolLatches;
        bus.counterFixture = counterFixture;
        bus.probeLineCounters = probeLineCounters;
        bus.fffdCount = fffdCount;
        bus.fffdUploadCount = fffdUploadCount;
        bus.cpu = &cpu;
        x.bus = &bus;
        y.bus = &bus;
        x.readyLimit = readyLimit;
        auto config = cpu.getJit().getConfig();
        config.externalBusBegin = 0x20000; // Just past the backed RAM.
        config.externalBusEnd = XIO_Reserved_High_First;
        cpu.getJit().setConfig(config);
        cpu.setExternalBusDevice(&bus);
    }
    cpu.setPC(0);
    unsigned linePollPC = 0xffffff, linePollReads = 0;
    bool dispatcherReported = false;
    constexpr TWord vectors[] = {0x36, 0x18};
    unsigned dispatcherPC = 0, irqIndex = 0, irqAt = 0, tick = 0;
    TWord lastActivationSlot = 0;
    bool irqActive = false, irqHandlerSeen = false, countersReported = false, activationWaitReported = false;
    TWord irqSP = 0, irqFrame = 0;
    for (unsigned i = 1; i <= steps; ++i) {
        auto pc = cpu.getPC().toWord();
        if (probeFirstSymbol && dispatcherPC && pc == dispatcherPC && irqIndex < std::size(vectors)) {
            if (irqActive && irqHandlerSeen && !cpu.hasPendingInterrupts()
                && cpu.regs().sp.var == irqSP && cpu.regs().r[7].var == irqFrame) {
                printf("LINE-IRQ-RETURN step=%u vector=%02x Y:003ee9=%06x Y:000018=%06x\n",
                       i, vectors[irqIndex], mem.get(MemArea_Y, 0x3ee9), mem.get(MemArea_Y, 0x18));
                irqActive = false;
                ++irqIndex;
                if (activationTicks && irqIndex == std::size(vectors)) {
                    ++tick;
                    const auto slot = mem.get(MemArea_X, 0x21);
                    if (tick == 1 || tick == activationTicks || tick % 50 == 0 || slot != lastActivationSlot)
                        printf("ACTIVATION-TICK tick=%u X:20=%06x X:21=%06x X:22=%06x X:2a=%06x\n",
                               tick, mem.get(MemArea_X,0x20), slot, mem.get(MemArea_X,0x22),
                               mem.get(MemArea_X,0x2a));
                    lastActivationSlot = slot;
                    if (tick < activationTicks) irqIndex = 0;
                }
                irqAt = i + 1;
            }
            if (!irqActive && irqIndex < std::size(vectors) && i >= irqAt) {
                const auto vector = vectors[irqIndex];
                // The synthetic line has drained the previous TX latch, as
                // the post-PMD clock does. The guest still owns its countdown
                // and callback pointers; do not manufacture a start request.
                if (activationTicks && vector == 0x36 && tick)
                    mem.set(MemArea_Y, 0x18, mem.get(MemArea_Y, 0x18) & 0x7fffff);
                const bool accepted = cpu.injectInterrupt(vector);
                printf("LINE-IRQ step=%u pc=%06x vector=%02x level=%d mask=%u accepted=%u Y:003ee9=%06x\n",
                       i, pc, vector, static_cast<int>(cpu.getInterruptLevel(vector)),
                       cpu.getSR().toWord() >> 8 & 3, accepted, mem.get(MemArea_Y, 0x3ee9));
                if (!accepted) return 11;
                if (probeRxMailbox && vector == 0x18 && mem.get(MemArea_Y, 0x3ee9) == 0) {
                    // Isolate the guest's DMA-completion path without inventing
                    // the line samples or forcing a training callback.
                    mem.set(MemArea_Y, 0x3ee9, 1);
                    bus.counterArmed = true;
                    if (activationTicks) bus.counterReads = bus.lineCounterReads = 0;
                    printf("LINE-DMA-POST step=%u Y:003ee9 = 000001 (synthetic completion)\n", i);
                }
                irqSP = cpu.regs().sp.var;
                irqFrame = cpu.regs().r[7].var;
                irqActive = true;
                irqHandlerSeen = false;
                irqAt = i;
            }
        }
        if (irqActive && i - irqAt > 2000) {
            printf("STOP step=%u pc=%06x line interrupt %02x did not return\n", i, pc, vectors[irqIndex]);
            return 12;
        }
        if (!program.count(pc)) {
            printf("STOP step=%u pc=%06x unmapped program address\n", i, pc);
            return 2;
        }
        auto op = mem.get(MemArea_P, pc);
        std::string line;
        auto size = cpu.disassembler().disassemble(line, op, program.count(pc+1) ? mem.get(MemArea_P, pc+1) : 0,
                                                   cpu.getSR().toWord(), 0, pc);
        if (!size || (size == 2 && !program.count(pc+1))) {
            printf("STOP step=%u pc=%06x missing or invalid instruction\n", i, pc);
            return 3;
        }
        bus.step = i;
        cpu.execInterpreter();
        auto next = cpu.getPC().toWord();
        // Recognize the taken start-gate branch relative to the callback
        // installed by the guest. Absolute PCs differ between firmware builds.
        if (activationTicks && !activationWaitReported && op == 0x0cc481
            && next == pc + 13 && pc == mem.get(MemArea_X, 0x22) + 2
            && program.count(pc - 2) && program.count(pc - 1)
            && mem.get(MemArea_P, pc - 2) == 0x44f000) {
            const TWord gateAddress = mem.get(MemArea_P, pc - 1);
            if (gateAddress == 0x3c1c || gateAddress == 0x3c19) {
                const TWord gateValue = mem.get(MemArea_X, gateAddress);
                if (!(gateValue & 2)) {
                    activationWaitReported = true;
                    printf("ACTIVATION-WAIT tick=%u pc=%06x X:%06x=%06x missing bit 1\n",
                           tick + 1, pc, gateAddress, gateValue);
                }
            }
        }
        if (!countersReported && bus.counterReads == 6) {
            countersReported = true;
            printf("RX-TOTALS step=%u OT=%06x,%06x RT=%06x,%06x\n", i,
                   mem.get(MemArea_X, 0x7e8e), mem.get(MemArea_X, 0x7e8f),
                   mem.get(MemArea_X, 0x7ec1), mem.get(MemArea_X, 0x7ec2));
        }
        if (irqActive && irqIndex == 1 && bus.lineCounterReads == 2 && op == 0x0be080)
            printf("RX-CALLBACK step=%u pc=%06x target=%06x entry=%06x\n",
                   i, pc, next, mem.get(MemArea_P, next));
        if (irqActive && !irqHandlerSeen && next == mem.get(MemArea_P, vectors[irqIndex] + 1) + 1) {
            irqHandlerSeen = true;
            printf("LINE-IRQ-ENTER step=%u vector=%02x target=%06x\n", i, vectors[irqIndex], next);
        }
        printf("%3u %06x %06x %-40s -> %06x\n", i, pc, op, line.c_str(), next);
        if (bus.unsupported) {
            if (bus.countSampleUsed) bus.logTable("after");
            return 6;
        }
        if (x.unknownAfterReady) return 9;
        if (op == 0x04bb04 && x.pollPC == pc && x.pollReads >= 3 && next < pc) {
            printf("STOP step=%u pc=%06x polling X:ffffbb bit 4 (stub reads zero)\n", i, pc);
            return 8;
        }
        // Both Award roles mark boot phase 18 immediately before entering
        // their dispatch loop. Observe the guest write; never patch its PC.
        if (!dispatcherReported && bus.rxEventObserved() && op == 0x0a7032
            && mem.get(MemArea_P, pc + 1) == 0x6c66
            && (mem.get(MemArea_X, 0x6c66) & 0x040000)) {
            dispatcherReported = true;
            dispatcherPC = next;
            irqAt = i + 1;
            printf("AWARD-DISPATCH step=%u pc=%06x entry=%06x X:006c66=%06x\n",
                   i, pc, next, mem.get(MemArea_X, 0x6c66));
        }
        if (probeYReconfigure && op == 0x0bae77 && next == pc + 1) { // BTST #23,Y:ffffee
            if (linePollPC != pc) linePollReads = 0;
            linePollPC = pc;
            ++linePollReads;
        }
        if (probeYReconfigure && linePollReads >= 3 && pc == linePollPC + 1 && next == linePollPC && !bus.rxEventPending()) {
            printf("STOP step=%u pc=%06x polling Y:ffffee bit 23 (stub reads zero)\n", i, linePollPC);
            return 10;
        }
        if (next == pc && !bus.readyPending()) {
            printf("STOP step=%u pc=%06x self-loop\n", i, pc);
            return 4;
        }
    }
    bus.finishYPort();
    auto counter = mem.get(MemArea_X, 0x6c70);
    printf("X:006c70 = %06x\n", counter);
    if (boot && !bus.accesses) {
        fprintf(stderr, "No external accesses traced; check the interpreter patch and image\n");
        return 7;
    }
    if (boot) printf("STOP step=%u pc=%06x dispatch budget\n", steps, cpu.getPC().toWord());
    return !probeYReconfigure && counter == 1 ? 0 : 5;
}
