#pragma once
#include "dsp56kEmu/dsp.h"
#include <array>
#include <string>

// Host and line sides of the firmware's SHOWTIME HDLC rings. The guest
// owns framing, stuffing, CRC, the consumer of the source ring and the
// producer of the wire ring. All three run inside the normal RX interrupt.
class Overhead {
    dsp56k::Memory& mem;
    const unsigned source, flags, length, accepted, packShift, gainBase, toneCount;
    const unsigned olrTask, taskFlag, promote, dispatch, idleTask, coefficientCountdown;
    // X:13 bit that asks the RT's idle task (P:694d -> P:0f10 -> P:0f82) to
    // refresh the SNR test parameter from the per-tone words at X:5c00.
    const unsigned refreshFlag;
    const std::array<unsigned,3> olrWait;
    bool olrRunning = false, olrDispatched = false;
    std::string pending, lastFrame;
    size_t pos = 0;
    unsigned frames = 0;
    unsigned x(unsigned addr) const { return mem.get(dsp56k::MemArea_X,addr); }
    void set(unsigned addr, unsigned word) { mem.set(dsp56k::MemArea_X,addr,word); }

public:
    std::string received;
    Overhead(dsp56k::Memory& m, bool rt, bool xenos, unsigned gains, unsigned tones)
        : mem(m), source(rt ? 0x3f60 : xenos ? 0x40c0 : 0x3f5f),
          flags(xenos ? 0x33 : 0x32), length(rt ? 0x3f70 : xenos ? 0x40d0 : 0x3f6f),
          accepted(rt ? 0x976c : xenos ? 0x9081 : 0x9018),
          packShift(rt ? 0x2fae : xenos ? 0x2f6e : 0x2f4b), gainBase(gains), toneCount(tones),
          olrTask(rt ? 0xb131 : xenos ? 0xae46 : 0xad99), taskFlag(xenos ? 0x21 : 0x20),
          promote(rt ? 0x8353 : xenos ? 0x7ee1 : 0x7e34), dispatch(rt ? 0x6764 : xenos ? 0x63bb : 0x6268),
          idleTask(rt ? 0x694d : xenos ? 0x6585 : 0x643b),
          coefficientCountdown(rt ? 0x3a54 : xenos ? 0x3a62 : 0x3a57),
          refreshFlag(rt ? 0x400000 : 0),
          olrWait(rt ? std::array<unsigned,3>{0xb16a,0xb1a0,0xb1d1} : xenos ?
              std::array<unsigned,3>{0xae7b,0xaeb1,0xaee2} : std::array<unsigned,3>{0xadd2,0xae08,0xae39}) {}

    // The interpreter executes REP 0 once. The firmware packs three
    // octets per word and requires zero shifts after the third octet.
    bool skipZeroRepeat(unsigned pc) const {
        return pc==packShift && mem.get(dsp56k::MemArea_P,pc)==0x06d220 &&
               mem.get(dsp56k::MemArea_P,pc+1)==0x0c1e90;
    }

    bool prepare(const std::string& input, const std::string& packet) {
        received.clear();
        if (input!="-" && (input.size()%2 || input.size()>126 ||
            input.find_first_not_of("0123456789abcdef")!=std::string::npos)) return false;
        for (size_t i=0; i+1<input.size(); i+=2) {
            unsigned octet=std::stoul(input.substr(i,2),nullptr,16);
            unsigned w = x(0x355c), next = 0x2500 + ((w+1)&63);
            if (w<0x2500 || w>=0x2540 || next==x(0x355b)) return false;
            mem.set(dsp56k::MemArea_Y,w,octet);
            set(0x355c,next);
        }
        if (!packet.empty()) {
            if (pos!=pending.size() || x(source)!=x(source+1) || x(0x3559)!=x(0x355a) ||
                packet.size()<4 || packet.size()>3036 || packet.size()%2 ||
                packet.find_first_not_of("0123456789abcdef")!=std::string::npos) return false;
            // Private address/control pair outside the firmware command set.
            pending = "ff03" + packet;
            pos = 0;
        }
        if (pos==pending.size()) return true;
        unsigned w=x(source), r=x(source+1);
        if (w<0x24c0 || w>=0x2500 || r<0x24c0 || r>=0x2500) return false;
        if (!pos) set(flags,x(flags)|0x20);
        while (pos<pending.size()) {
            unsigned next=0x24c0+((w+1)&63);
            if (next==r) break;
            mem.set(dsp56k::MemArea_Y,w,std::stoul(pending.substr(pos,2),nullptr,16));
            pos+=2;
            w=next;
        }
        set(source,w);
        if (pos==pending.size()) set(flags,x(flags)|0x10);
        return true;
    }

    // Observe the completed frame before the management dispatcher
    // consumes its valid bit. Never use the submitted packet for RX.
    void observe(unsigned pc) {
        if (pc!=accepted || !(x(flags)&0x80)) return;
        unsigned n=x(length);
        if (n>1518) return;
        const char* hex="0123456789abcdef";
        lastFrame.clear();
        for (unsigned i=0; i<n+2; ++i) {
            unsigned word=mem.get(dsp56k::MemArea_Y,0x3a00+i/3);
            unsigned byte=(word>>(16-8*(i%3)))&255;
            lastFrame+=hex[byte>>4];
            lastFrame+=hex[byte&15];
        }
        ++frames;
        if (n>=2 && lastFrame.compare(0,4,"ff03")==0) received+=lastFrame.substr(4);
    }

    void reportEoc() const {
        printf("EOC %u %s\n",frames,lastFrame.empty() ? "-" : lastFrame.c_str());
    }

    void reportTxMap() const {
        // Guest working B&G RAM, not a readback of the active modulator.
        printf("TXMAP");
        for (unsigned i=0;i<toneCount;++i) printf(" %x",x(gainBase+i));
        puts("");
    }

    bool coefficientTick() const {
        return (olrRunning && (mem.get(dsp56k::MemArea_Y,0x18)&0x8000)) ||
               (olrDispatched && x(coefficientCountdown));
    }
    bool handledOlr() const { return olrDispatched; }

    // Boot (Award OT P:6401-6403) parks the deferred-task slot X:2e on the
    // idle task, as X:2d is. The runner enters after boot; seed it so that
    // P:5b7 can schedule SHOWTIME work there.
    void parkTaskSlot() {
        if (x(0x2d)==idleTask && !x(0x2e)) set(0x2e,idleTask);
    }

    bool runOlrWork(dsp56k::DSP& cpu, unsigned idle) {
        if (!olrRunning && x(0x2d)!=idleTask && x(0x2d)!=olrTask) {
            // A task the guest promoted itself, such as the OT's post-switch
            // table update P:ad03: run the main loop's dispatch for it.
            cpu.setPC(dispatch);
            olrRunning=true;
        }
        if (!olrRunning && x(0x2d)==idleTask && (x(0x13)&refreshFlag)) {
            // The main loop dispatches the idle task between symbols. The
            // runner elides it except while it has a refresh to do.
            cpu.setPC(dispatch);
            olrRunning=true;
        }
        if (!olrRunning) {
            if (x(0x2e)!=olrTask || !(mem.get(dsp56k::MemArea_Y,taskFlag)&2)) return true;
            if (x(0x2d)!=idleTask) return false;
            cpu.setPC(promote);
            for (unsigned i=0;i<64 && cpu.getPC().toWord()!=promote+7;++i) cpu.execInterpreter();
            if (cpu.getPC().toWord()!=promote+7 || x(0x2d)!=olrTask) return false;
            cpu.setPC(dispatch);
            olrRunning=true;
            olrDispatched=true;
        }
        for (unsigned i=0;i<100000;++i) {
            auto pc=cpu.getPC().toWord();
            if (pc==dispatch+3) {
                if (x(0x2d)!=idleTask || cpu.regs().sp.var) return false;
                cpu.setPC(idle);
                olrRunning=false;
                return true;
            }
            if (!pc || pc>=0x20000) break;
            observe(pc);
            cpu.execInterpreter();
            // Background tasks that read line memory in blocks (OT P:a0f4,
            // RT P:a7fc) post line-service jobs as X:16 bits and poll each
            // with "nop; brset #n,x:$16,nop" until the line service clears it.
            const unsigned word=mem.get(dsp56k::MemArea_P,pc);
            if ((word&0xffffe0)==0x0c96a0 && cpu.getPC().toWord()==pc-1 &&
                mem.get(dsp56k::MemArea_P,pc-1)==0 && (x(0x16)>>(word&31)&1))
                return true;
            // These guest polling loops wait for the symbol interrupt. Leave
            // the interpreter and call stack live at the wait instruction.
            if (cpu.getPC().toWord()==pc)
                return pc==olrWait[0] || pc==olrWait[1] || pc==olrWait[2];
        }
        return false;
    }

    bool drain(std::string& wire) {
        unsigned r=x(0x3559), w=x(0x355a);
        if (r<0x49c0 || r>=0x49e0 || w<0x49c0 || w>=0x49e0) return false;
        const char* hex="0123456789abcdef";
        while (r!=w) {
            unsigned byte=x(r);
            if (byte>255) return false;
            wire+=hex[byte>>4];
            wire+=hex[byte&15];
            r=0x49c0+((r+1)&31);
        }
        set(0x3559,r);
        return true;
    }
};
