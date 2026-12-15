#include "dsp56kEmu/dsp.h"
#include "dsp56kEmu/peripherals.h"
#include "dsp56kEmu/externalbusdevice.h"
#include "overhead.h"
#include "ptm.h"
#include <cstdio>
#include <cstring>
#include <map>
#include <set>
#include <string>
#include <vector>
using namespace dsp56k;
#ifdef META_PTM_RTL
#include "rtl.h"
class BoardIo : public PeripheralsNop {
public:
    RtlPort* port=nullptr;
    unsigned samples=0;
    void write(TWord addr,TWord value) override {
        if (port && (addr==0xffff94 || addr==0xffffa3)) port->configure(false,addr,value);
    }
    TWord read(TWord addr,Instruction) override {
        if (port && addr==0xffff90) {
            ++samples;
            return port->locked() ? 1u<<13 : 0;
        }
        return 0;
    }
};
static BoardIo board;
// Y:ffffcd selects a word in the line engine's memory and Y:ffffcc
// transfers successive words. Retain guest writes; unwritten words read 0.
struct LineMemory {
    TWord address=0;
    std::map<TWord,TWord> words;
    TWord peek(TWord at) const {
        auto it=words.find(at&0xffffff);
        return it==words.end() ? 0 : it->second;
    }
    TWord read() { return peek(address++); }
    void write(TWord value) { words[address++&0xffffff]=value&0xffffff; }
};
static LineMemory lineMemory;
class LineIo : public PeripheralsNop {
    TWord rxControl=0, coefficientAddress=0, coefficientWord=0;
    TWord modulationCommand=0, modulationAddress=0, modulationControl=0;
    std::array<std::array<TWord,2>,0x8000> coefficients{};
    std::array<TWord,0x3000> modulation{};
    std::array<bool,0x3000> uploaded{};
public:
    TWord read(TWord addr,Instruction) override {
        if (addr==0xffffcc) return lineMemory.read();
        if (addr==0xffffcd) return lineMemory.address;
        if (addr==0xfffff9) return coefficientService ? 0x800000 : 0;
        if (addr==0xfffffc) return coefficients[coefficientAddress][coefficientWord++&1];
        if (addr==0xffffeb) return modulationControl;
        return addr==0xffffe7 ? rxControl : 0;
    }
    void write(TWord addr,TWord value) override {
        if (addr==0xffffcd) lineMemory.address=value&0xffffff;
        if (addr==0xffffcc) lineMemory.write(value);
        if (addr==0xfffffd) {
            coefficientAddress=value&0x7fff;
            coefficientWord=0;
        }
        if (addr==0xfffffc) coefficients[coefficientAddress][coefficientWord++&1]=value;
        if (addr==0xffffed) modulationAddress=value&0xffff;
        if (addr==0xffffec && modulationAddress<modulation.size()) {
            modulation[modulationAddress]=value;
            uploaded[modulationAddress++]=true;
        }
        if (addr==0xffffeb) modulationControl=value;
        if (addr==0xfffa0a) modulationCommand=value;
        if (!board.port) return;
        if (addr==0xffffe7) {
            rxControl=value;
            board.port->configure(true,addr,value);
        }
        if (addr==0xfffff6 && value==0x40000) board.port->service();
    }
    bool coefficientService=false;
    void reportTx(unsigned count) const {
        const unsigned selected=modulationControl&0x100 ? 0x2400 : 0x1800;
        printf("PHYTX %x %x",modulationCommand,selected);
        for (unsigned i=0;i<count && selected+i<modulation.size();++i) {
            if (uploaded[selected+i]) printf(" %x",modulation[selected+i]);
            else printf(" -");
        }
        puts("");
    }
};
static LineIo lineIo;
#endif

// Retain path registers for the DSP read/modify/write sequence.
class LineBus final : public IExternalBusDevice {
public:
    TWord read(TWord) override { return 0; }
    TWord regs[512]={};
    TWord read(EMemArea area,TWord a) override {
#ifdef META_PTM_RTL
        if (area==MemArea_Y && (a==0xfffffc || a==0xffffcc || a==0xffffcd))
            return lineIo.read(a,Instruction{});
#endif
        return area==MemArea_Y && a>=0xfffb00 && a<0xfffd00 ? regs[a-0xfffb00] : 0;
    }
    void write(TWord,TWord) override {}
    void write(EMemArea area,TWord a,TWord v) override {
#ifdef META_PTM_RTL
        if (area==MemArea_Y && (a==0xfffffc || a==0xfffffd || a==0xffffec || a==0xfffa0a ||
                                a==0xffffcc || a==0xffffcd))
            lineIo.write(a,v);
#endif
        if (area==MemArea_Y && a>=0xfffb00 && a<0xfffd00) {
            regs[a-0xfffb00]=v;
#ifdef META_PTM_RTL
            if (board.port && (a&255)<=8) board.port->configure(true,a,v);
#endif
        }
    }
};

// Board request at an idle boundary. Execute the package's own long JSR
// and reflected CRC update, preserving the interrupted scheduler context.
static bool boardFcs(DSP& cpu, unsigned call, const std::string& hex) {
    auto& mem = cpu.memory();
    unsigned entry = mem.get(MemArea_P,call+1);
    if (hex.size()>3036 || hex.size()%2 ||
        hex.find_first_not_of("0123456789abcdef")!=std::string::npos ||
        mem.get(MemArea_P,call)!=0x0bf080 || entry>=0xffe0 ||
        mem.get(MemArea_P,entry)!=0x200043 || mem.get(MemArea_P,entry+2)!=0x8408)
        return false;
    auto saved = cpu.regs();
    cpu.regs().a.var = uint64_t(0xffff)<<32;
    for (size_t i=0; i<hex.size(); i+=2) {
        cpu.regs().x.var = std::stoul(hex.substr(i,2),nullptr,16);
        cpu.setPC(call);
        cpu.execInterpreter();
        for (unsigned j=0; j<20; ++j) {
            unsigned pc = cpu.getPC().toWord();
            if (pc<entry || pc>=entry+22) return false;
            cpu.execInterpreter();
        }
        if (cpu.getPC().toWord()!=call+2 || cpu.regs().sp.var) return false;
    }
    unsigned fcs = (cpu.regs().a.var>>32 & 0xffff)^0xffff;
    cpu.regs() = saved;
    printf("FCS %04x\n",fcs);
    fflush(stdout);
    return true;
}

// A single persistent DSP. The parent releases both endpoints at the
// same 17a symbol boundary. Only idle spins between interrupts are elided.
template<class Port=Ptm>
static int symbolClock(DSP& cpu, unsigned txTick, unsigned rxTick, Overhead& link, Port* ptm, unsigned crcCall=0,
                       unsigned status=0, unsigned timerDispatch=0, unsigned priorityInit=0,
                       unsigned transmitTones=0, bool awardOt=false, unsigned detectorTones=0) {
    auto& mem = cpu.memory();
    constexpr unsigned idle = 0x0a; // JMP to self in all three vector tables
    constexpr unsigned tx = 0x36, rx = 0x18, dma = 0x1a, esai = 0x78, lineVector = 0x2c;
    cpu.setPC(idle);
    cpu.regs().sr.var &= ~0x300; // unmask interrupts
    cpu.setInterruptLevel(tx,2);
    cpu.setInterruptLevel(rx,2);
    cpu.setInterruptLevel(dma,2);
    cpu.setInterruptLevel(esai,2);
    cpu.setInterruptLevel(lineVector,2);
    // Channel zero is the only active slot in the external DMA scheduler.
    mem.set(MemArea_Y,0x3ee0,mem.get(MemArea_Y,0x3ee0)|0x10);
    if (status) cpu.setInterruptLevel(0x28,2);
    unsigned long long now = 0, deadline;
    bool olrClock = false;
    // Award endpoints: the Sync detector's tone count (OT X:4060, RT X:4061)
    // is nonzero once its tables are committed.
    const bool lineTimerVector = detectorTones && mem.get(MemArea_P,lineVector)==0x0bf080;
    auto detectorLive = [&]() { return lineTimerVector && mem.get(MemArea_X,detectorTones); };
    const bool awardRt = detectorTones==0x4061;
    auto interrupt = [&](unsigned vector, unsigned dispatch) {
        const auto resume=cpu.getPC().toWord();
        const auto sp=cpu.regs().sp.var, frame=cpu.regs().r[7].var;
        if (!cpu.injectInterrupt(vector)) return false;
        unsigned hits = 0;
        // Watchdog for a wedged peripheral or a guest that fails to RTI.
        for (unsigned i=0; i<100000; ++i) {
            unsigned pc = cpu.getPC().toWord();
            const bool restored=cpu.regs().sp.var==sp && cpu.regs().r[7].var==frame;
            if (!cpu.hasPendingInterrupts() && (pc==resume || (olrClock && hits && restored)))
                return hits==1 && restored;
            if (!pc || pc>=0x20000) break;
            if (pc==dispatch) ++hits;
            if (link.skipZeroRepeat(pc) && !cpu.regs().r[2].var) {
                cpu.setPC(pc+2);
                continue;
            }
            link.observe(pc);
            cpu.execInterpreter();
        }
        return false;
    };
    link.parkTaskSlot();
    if (getchar()!='!' || getchar()!='\n') return 55;
    puts(status ? "READY RTL" : ptm ? "READY EXTENSION" : "READY BOARD");
    fflush(stdout);
    const auto start = cpu.getInstructionCounter();
    char line[7600];
    while (fgets(line,sizeof(line),stdin)) {
        if (!now && strcmp(line,"OLR\n")==0) {
#ifdef META_PTM_RTL
            if (!priorityInit) return 75;
            // Execute the guest's two idle-EOC priority instructions.
            cpu.setPC(priorityInit);
            cpu.execInterpreter();
            cpu.execInterpreter();
            if (cpu.getPC().toWord()!=priorityInit+3) return 75;
            cpu.setPC(idle);
            // Register-indirect parallel moves reach the coefficient port
            // through the memory bus rather than the short I/O decoder.
            auto config=cpu.getJit().getConfig();
            config.externalBusEnd=0xfffffe;
            cpu.getJit().setConfig(config);
            olrClock=true;
            puts("OLR READY");
            fflush(stdout);
            continue;
#else
            return 75;
#endif
        }
#ifdef META_PTM_RTL
        // Accepted before the first symbol or between symbols, where the
        // guest's own background planner could equally have finished.
        if (olrClock && (awardOt || awardRt) && strncmp(line,"OLR PLAN ",9)==0) {
            unsigned k0,g0,b0,k1,g1,b1;
            if (sscanf(line+9,"%u %u %u %u %u %u",&k0,&g0,&b0,&k1,&g1,&b1)!=6 ||
                k0>=k1 || k1>=4096 || g0>=4096 || g1>=4096 || b0>=16 || b1>=16 ||
                (mem.get(MemArea_Y,0x20)&4) || (mem.get(MemArea_X,0x31)&4)) return 76;
            // Emulate the Award planner's result hand-off (OT P:a92c–a953,
            // RT P:acc4–acec): X:1100 holds tone/bit-gain pairs, the row
            // count (OT X:3a67, RT X:3a64), Type 1 in OT X:4157 / RT X:4166,
            // and Y:20 bit 2 posts the result. The guest builds and frames EOC.
            mem.set(MemArea_X,0x1100,k0);
            mem.set(MemArea_X,0x1101,g0<<4|b0);
            mem.set(MemArea_X,0x1102,k1);
            mem.set(MemArea_X,0x1103,g1<<4|b1);
            mem.set(MemArea_X,awardRt ? 0x3a64 : 0x3a67,2);
            mem.set(MemArea_X,awardRt ? 0x4166 : 0x4157,4);
            mem.set(MemArea_X,awardRt ? 0x3f6a : 0x3f69,0);
            mem.set(MemArea_Y,0x20,mem.get(MemArea_Y,0x20)|4);
            puts("OLR PLAN READY");
            fflush(stdout);
            continue;
        }
        if (olrClock && strcmp(line,"PHYTX\n")==0) {
            lineIo.reportTx(transmitTones);
            fflush(stdout);
            continue;
        }
#endif
        if (strncmp(line,"PEEK ",5)==0) {
            // Read-only RAM inspection for tests: PEEK X|Y|P <hex addr> <count>.
            char area=0;
            unsigned addr=0,count=0;
            if (sscanf(line+5,"%c %x %u",&area,&addr,&count)!=3 || !count || count>256 ||
                addr+count>0x20000 || !strchr("XYP",area)) return 77;
            const auto space=area=='X' ? MemArea_X : area=='Y' ? MemArea_Y : MemArea_P;
            printf("PEEK");
            for (unsigned i=0;i<count;++i) printf(" %x",mem.get(space,addr+i));
            puts("");
            fflush(stdout);
            continue;
        }
#ifdef META_PTM_RTL
        if (strncmp(line,"LINE ",5)==0) {
            // Read-only view of the line memory behind Y:ffffcd/cc.
            unsigned addr=0,count=0;
            if (sscanf(line+5,"%x %u",&addr,&count)!=2 || !count || count>256 || addr+count>0x1000000) return 77;
            printf("LINE");
            for (unsigned i=0;i<count;++i) printf(" %x",lineMemory.peek(addr+i));
            puts("");
            fflush(stdout);
            continue;
        }
        if (strncmp(line,"LINESET ",8)==0) {
            // The line engine's receive path: LINESET <hex addr> <hex words...>
            // stores words (FFT output, FEQ coefficients) behind Y:ffffcd/cc.
            char* cursor=line+8;
            unsigned addr=0;
            int used=0;
            if (sscanf(cursor,"%x%n",&addr,&used)!=1) return 77;
            cursor+=used;
            unsigned value=0, count=0;
            while (sscanf(cursor,"%x%n",&value,&used)==1) {
                lineMemory.words[(addr+count++)&0xffffff]=value&0xffffff;
                cursor+=used;
            }
            if (!count) return 77;
            puts("LINESET");
            fflush(stdout);
            continue;
        }
#endif
        if (strcmp(line,"EOC\n")==0 || strcmp(line,"TXMAP\n")==0) {
            if (line[0]=='E') link.reportEoc();
            else link.reportTxMap();
            fflush(stdout);
            continue;
        }
        if (!ptm && strncmp(line,"FCS ",4)==0) {
            if (!now || !boardFcs(cpu,crcCall,std::string(line+4,strcspn(line+4,"\n")))) return 67;
            continue;
        }
#ifdef META_PTM_RTL
        if (status && strcmp(line,"STATUS\n")==0) {
            printf("STATUS %u %u %u %u %u %u\n",board.samples,board.port->locked(),
                   mem.get(MemArea_X,status),mem.get(MemArea_X,0x1548),mem.get(MemArea_X,0x1549),
                   mem.get(MemArea_X,0x1555));
            fflush(stdout);
            continue;
        }
#endif
        char input[128]={};
        char packet[3038]={};
        char bearer[1042]={}, ethernet[3038]={};
        unsigned demand=0;
        int fields=sscanf(line,"%llu %127s %3037s %u %1041s %3037s",
                          &deadline,input,packet,&demand,bearer,ethernet);
        if (fields!=1 && fields!=5 && fields!=6) return 60;
        if (!deadline) break;

        if (!link.prepare(input,packet[0]=='-' ? "" : packet)) return 61;
        if (!ptm && (demand || fields==6 || (fields==5 && std::string(bearer)!="-"))) return 65;
        if (ptm && !ptm->post(demand,bearer[0]=='-' ? "" : bearer,ethernet)) return 65;
        if (deadline!=now+250) return 56;
        // The TX latch was drained by the line. Queue RX channel zero.
        mem.set(MemArea_Y,0x18,mem.get(MemArea_Y,0x18)&0x7fffff);
        // The line engine latches the DSP's symbol control word X:a into
        // Y:a at the symbol boundary; handlers act on Y:a and clear both.
        // On the Award OT with ESAI clocked, the guest's own latch (P:49a,
        // X:1..b to Y:1..b) does this inside the ESAI service.
        if (olrClock) mem.set(MemArea_Y,0xa,mem.get(MemArea_X,0xa));
        if (timerDispatch && !interrupt(0x28,timerDispatch)) return 70;
        if (!interrupt(tx,txTick)) return 57;
#ifdef META_PTM_RTL
        if (link.coefficientTick()) {
            lineIo.coefficientService=true;
            // The first instruction is a JSR executed within interrupt
            // entry; dispatch observation starts at its return address.
            const bool done=interrupt(esai,mem.get(MemArea_P,esai+1)+1);
            lineIo.coefficientService=false;
            if (!done || (mem.get(MemArea_Y,0x18)&0x8000)) {
                std::fprintf(stderr,"ESAI coefficient service: done=%d pc=%x y:18=%x\n",
                    done,cpu.getPC().toWord(),mem.get(MemArea_Y,0x18));
                return 75;
            }
        }
#endif
        // ESAI (vector 78, OT P:5d78, RT P:46b7) is the per-symbol receive
        // service: pilot tracking, the tone map bank countdown X:3a5a and
        // the symbol handshake Y:3ee9 that the RX service consumes. Once the
        // Sync detector runs, clock it on the Award endpoint with the masks
        // reset (OT P:6180-618a) seeds; otherwise post the handshake directly.
        const bool esaiSymbol = olrClock && detectorLive()
#ifdef META_PTM_RTL
            && !link.coefficientTick()
#endif
            ;
        if (esaiSymbol) {
            if (!mem.get(MemArea_Y,0x3ee5)) {
                mem.set(MemArea_Y,0x3ee0,mem.get(MemArea_Y,0x3ee0)|1);
                mem.set(MemArea_Y,0x3ee1,0x8421);
                mem.set(MemArea_Y,0x3ee5,0x111);
            }
            if (!interrupt(esai,mem.get(MemArea_P,esai+1)+1) || !mem.get(MemArea_Y,0x3ee9)) {
                std::fprintf(stderr,"ESAI symbol service: pc=%x y:3ee9=%x\n",cpu.getPC().toWord(),
                             mem.get(MemArea_Y,0x3ee9));
                return 79;
            }
        } else {
            mem.set(MemArea_Y,0x3ee9,1);
        }
        if (!interrupt(rx,rxTick) || mem.get(MemArea_Y,0x3ee9)) {
            std::fprintf(stderr,"RX service: pc=%x sp=%x y:3ee9=%x\n",cpu.getPC().toWord(),
                         cpu.regs().sp.var,mem.get(MemArea_Y,0x3ee9));
            return 58;
        }
        // The guest RX tail posts its own DMA1 completion callback. Clock
        // that vector rather than calling the EOC parser from the host.
        if (olrClock) {
            unsigned callback=mem.get(MemArea_Y,0x17);
            if (callback && (!interrupt(dma,callback) || mem.get(MemArea_Y,0x17))) return 73;
            if (!link.runOlrWork(cpu,idle)) {
                std::fprintf(stderr,"background task: pc=%x x:2d=%x x:2e=%x x:16=%x sp=%x\n",
                             cpu.getPC().toWord(),mem.get(MemArea_X,0x2d),mem.get(MemArea_X,0x2e),
                             mem.get(MemArea_X,0x16),cpu.regs().sp.var);
                return 74;
            }
            // Timer 2 compare (vector 2C): the per-symbol line-control
            // service. It runs the Sync detector, the receive switch
            // countdown, and copies Y:a bit 1 into X:17 bit 4.
            // Only once the Sync detector tables are committed: with no
            // tones the detector would accept any symbol as Sync.
            const bool lineTimer = detectorLive();
            if (lineTimer && !interrupt(lineVector,mem.get(MemArea_P,lineVector+1)+1)) {
                std::fprintf(stderr,"line timer service: pc=%x\n",cpu.getPC().toWord());
                return 78;
            }
        }
        // OLR updates the training flags; the persistent SHOWTIME mode
        // and both line-lock checks must still hold. X:14 bit 14 is the
        // transmit Sync polarity, which a Syncflag after an accepted OLR
        // toggles (OT P:68d4); bit 18 is the received Sync polarity once
        // the detector runs.
        const auto showtimeFlags=(link.handledOlr() ? 0 : 0x4000) |
            (detectorLive() ? 0 : 0x40000);
        if ((mem.get(MemArea_X,0x6c6c)&10)!=10 ||
            (mem.get(MemArea_X,0x6c35)&0x300)!=0x300 ||
            (mem.get(MemArea_X,0x14)&showtimeFlags)!=showtimeFlags ||
            mem.get(MemArea_Y,0x1e2c)!=6) {
            std::fprintf(stderr,"SHOWTIME state: %x %x %x %x pc=%x\n",mem.get(MemArea_X,0x6c6c),
                mem.get(MemArea_X,0x6c35),mem.get(MemArea_X,0x14),mem.get(MemArea_Y,0x1e2c),cpu.getPC().toWord());
            return 59;
        }
        now = deadline;
        std::string out;
        if (!link.drain(out)) return 62;
        printf("CLOCK %llu %llu %u %u %s %s",now,
               static_cast<unsigned long long>(cpu.getInstructionCounter()-start),
               mem.get(MemArea_X,0x1f),mem.get(MemArea_X,0x20),out.empty() ? "-" : out.c_str(),
               link.received.empty() ? "-" : link.received.c_str());
        if (ptm) {
            if (!ptm->report()) return 66;
        } else {
            puts(" - - 0");
        }
        fflush(stdout);
    }
    return 0;
}

int main(int argc, char** argv) {
    static DefaultMemoryValidator validator;
    static Memory mem(validator, 0x20000, 0x20000, 0x20000);
#ifdef META_PTM_RTL
    auto& x=board;
    auto& y=lineIo;
#else
    static PeripheralsNop x, y;
#endif
    static DSP cpu(mem, &x, &y);
    const EMemArea spaces[] = {MemArea_P, MemArea_X, MemArea_Y};
    std::set<unsigned> program;
    unsigned a, v;
    // The channel estimator's result RAM as the image supplies it: one SNR
    // word per receive tone from Y:100 (see estimate() in native.py).
    std::map<unsigned,unsigned> estimatorWords;
    while (scanf("%x%x", &a, &v) == 2) {
        if (a >> 22 >= 3 || (a & 0x3fffff) >= 0x20000 || v > 0xffffff) return 1;
        if (a < 0x20000) program.insert(a);
        if (a >= 0x800100 && a < 0x800500) estimatorWords[a & 0xfff] = v;
        mem.set(spaces[a >> 22], a & 0x3fffff, v);
    }
    const std::string option = argc > 3 ? argv[argc-1] : "";
    const bool discovery = option == "--discovery" || option.rfind("--discovery=", 0) == 0;
    const std::string frames = discovery && option.size() > 12 ? option.substr(12) : "";
    std::vector<std::string> inputs;
    for (size_t pos=0; pos<frames.size();) {
        auto end = frames.find(',', pos);
        inputs.push_back(frames.substr(pos, end-pos));
        if (end == std::string::npos) break;
        pos = end+1;
    }
    const bool advance = !frames.empty() && frames.back()==',';
    const std::string soc = inputs.empty() ? "" : inputs[0];
    auto validHex = [](const std::string& data, size_t limit) {
        return data.size() <= limit && data.size()%2 == 0 &&
               data.find_first_not_of("0123456789abcdefABCDEF") == std::string::npos;
    };
    if (option == "--discovery=" || inputs.size()>10) return 6;
    for (const auto& wire : inputs)
        if (wire.empty() || !validHex(wire,4096)) return 6;
    if (discovery) --argc;
    bool extension = discovery && argc>3 && std::string(argv[argc-1])=="--clock-extension";
    bool rtl = discovery && argc>3 && std::string(argv[argc-1])=="--clock-rtl";
#ifndef META_PTM_RTL
    if (rtl) {
        fprintf(stderr,"Rebuild metaHandshake with -DMETA_VERILATOR_ROOT for RTL PTM\n");
        return 68;
    }
#endif
    bool streaming = rtl || extension || (discovery && argc>3 && std::string(argv[argc-1])=="--clock");
    if (streaming) --argc;
    if (argc < 3 || argc > 12) return 1;
    auto entry = std::stoul(argv[1], nullptr, 16);
    auto event = std::stoul(argv[2], nullptr, 16);
    // Seed the two trace pointers as in Award RT P:008ca5 and enter
    // immediately before the transition lookup and transmit dispatch.
    const unsigned logBase = entry == 0x850a ? 0x20e1 : 0x20d7;
    mem.set(MemArea_Y, logBase-1, logBase);
    mem.set(MemArea_Y, 0x1eb1, logBase+0x40);
    mem.set(MemArea_Y, 0x1eaf, 0);
    mem.set(MemArea_Y, 0x1eac, event);
    const bool remote = entry == 0x8d11;
    const bool xenos = entry == 0x850a;
    const unsigned flags = xenos ? 0x33 : 0x32;
    const unsigned rx = remote ? 0x8a26 : xenos ? 0x823b : 0x81ae;
    const unsigned parse = remote ? 0x8ce7 : xenos ? 0x84e0 : 0x8460;
    int decision = -1;
    static LineBus bus;
    if (streaming) {
#ifdef META_PTM_RTL
        if (rtl) {
            static RtlPort port;
            board.port=&port;
        }
#endif
        auto config = cpu.getJit().getConfig();
        config.externalBusBegin = 0xff0000;
        config.externalBusEnd = XIO_Reserved_High_First;
        cpu.getJit().setConfig(config);
        cpu.setExternalBusDevice(&bus);
    }

    auto runTo = [&](unsigned start, unsigned end) {
        cpu.setPC(start);
        for (unsigned i = 0; i < 250000; ++i) {
            unsigned pc = cpu.getPC().toWord();
            if (pc == end && !cpu.regs().sp.var) return true;
            if (!program.count(pc)) break;
            // The line model supplies the equalized SYNCHRO hard decision
            // at the slicer output. The DSP still owns the sequence detector.
            if (decision >= 0 && pc == (remote ? 0x79a0u : xenos ? 0x7530u : 0x7473u)) {
                mem.set(MemArea_X, 0xf, decision);
                cpu.setPC(pc+1);
                continue;
            }
            cpu.execInterpreter();
        }
        fprintf(stderr,"stopped %x -> %x at %x\n",start,end,cpu.getPC().toWord());
        return false;
    };
    // Execute the original JSR that constructs SPar(1) from the
    // installed parameter-handler table. Uninitialized RAM omits VDSL2.
    const unsigned init = remote ? 0x8cd3 : xenos ? 0x84d0 : 0x8450;
    const unsigned spar = xenos ? 0x7daa : 0x7da1;
    if (!runTo(init-5, init+2)) return 11;
    printf("SPAR %06x %06x\n", mem.get(MemArea_X, spar), mem.get(MemArea_X, spar+1));
    // Keep the CPU and negotiated state across received frames.
    for (int arg = 3; arg < argc; ++arg) {
        std::string wire(argv[arg]);
        // Retire TX. Reasserting bit 7 between CL segments loses the
        // guest's receive context and produces an endless ACK2 loop.
        auto state = mem.get(MemArea_X, flags);
        mem.set(MemArea_X, flags, (state & ~0x4000u) | (arg == 3 ? 0x80u : 0u));
        mem.set(MemArea_Y, 0x1ea3, 0x1908);
        if (remote && wire == "next") {
            if (!runTo(0x8ce5, arg+1 < argc ? entry+3 : entry)) return 7;
            continue;
        }
        if (!validHex(wire, 512)) return 6;
        if (remote && arg == 3 && !runTo(0x8ce5, entry+3)) return 7;
        mem.set(MemArea_Y, 0x3600, 0);
        for (size_t i = 0; i < wire.size(); i += 2) {
            mem.set(MemArea_Y, 0x1e5f, std::stoul(wire.substr(i, 2), nullptr, 16));
            if (!runTo(rx, rx+0x7a)) return 8;
        }
        unsigned status = mem.get(MemArea_X, flags);
        printf("RX %06x length %u\n", status, mem.get(MemArea_Y, 0x1907));
        if ((status & 0x41) != 1) return 9;
        if (!runTo(parse, entry)) {
            fprintf(stderr,"parse stopped %x\n",cpu.getPC().toWord());
            return 10;
        }
        printf("EVENT %06x STATE %06x\n",mem.get(MemArea_Y,0x1eac),mem.get(MemArea_Y,0x1eaf));
        if (arg+1 < argc && !runTo(entry, entry+3)) return 12;
    }
    cpu.setPC(entry);
    for (unsigned i = 0; i < 50000; ++i) {
        auto pc = cpu.getPC().toWord();
        if (!program.count(pc)) return 2;
        if (pc == entry+3 && !cpu.regs().sp.var) {
            if (!remote) {
                // Local and peer profile bytes (six payload bits per byte).
                printf("PROFILES %06x %06x\n", mem.get(MemArea_X, spar+6),
                       mem.get(MemArea_X, spar+7));
            }
            auto n = mem.get(MemArea_Y, 0x3600);
            if (!n) {
                printf("IDLE state %x transition %06x\n",mem.get(MemArea_Y,0x1eaf),
                       mem.get(MemArea_Y,mem.get(MemArea_Y,logBase-1)-1));
                return 0;
            }
            if (n < 4 || n > 256) return 3;
            printf("TRANSITION %06x STEPS %u BODY ", mem.get(MemArea_Y, mem.get(MemArea_Y, logBase-1)-1), i);
            for (unsigned j = 1; j <= n; ++j) {
                auto octet = mem.get(MemArea_Y, 0x3600+j);
                if (octet > 255) return 4;
                printf("%02x", octet);
            }
            puts("");
            if (discovery) {
                if (mem.get(MemArea_Y, 0x1eaf) != (remote ? 5u : 7u)) return 13;
                mem.set(MemArea_Y, 0x1ea2, 0x3601);
                unsigned tx = remote ? 0x8afa : xenos ? 0x830f : 0x8282;
                for (unsigned j=0; j<n+8; ++j)
                    if (!runTo(tx, tx+0x26)) return 18;
                if (!runTo(entry+3, remote ? 0x8d17 : xenos ? 0x8510 : 0x8490)) return 14;
                auto emit = [&](const char* name, unsigned task) {
                    unsigned cb = remote ? 0x417b : xenos ? 0x4657 : 0x4456;
                    unsigned len = mem.get(MemArea_X, 0x329d);
                    if (!len || len > 2048) return false;
                    printf("%s %06x ", name, task);
                    for (unsigned j=0; j<len; ++j) {
                        if (!runTo(cb, cb+2)) return false;
                        printf("%02x",(mem.get(MemArea_X, 1) >> 4) & 255);
                    }
                    puts("");
                    return true;
                };
                // Schedule one discovery task and clock its SOC symbol callback.
                auto transmit = [&]() {
                    unsigned start = remote ? 0x4ccc : xenos ? 0x4885 : 0x4686;
                    if (!runTo(start, start + (remote ? 6 : 7))) return false;
                    unsigned task = mem.get(MemArea_Y, 0x16);
                    if (!runTo(task, remote ? 0x4d4e : xenos ? 0x4937 : 0x4744)) return false;
                    return emit(remote ? "RMSG1" : "SIGNATURE", task);
                };
                if (!remote && !transmit()) return 15;
                if (soc.empty()) return remote ? 16 : 0;
                // Receive the recovered octets through the guest HDLC routine.
                unsigned base = remote ? 0x8550 : xenos ? 0x80ce : 0x8025;
                auto receive = [&](const std::string& wire) {
                    if (!runTo(base, base+0x12)) return 19;
                    for (size_t j=0; j<wire.size(); j+=2) {
                        cpu.regs().a.var = uint64_t(std::stoul(wire.substr(j,2),nullptr,16)) << 8;
                        if (!runTo(base+0x15, base+0xe6)) return 20;
                    }
                    unsigned status = mem.get(MemArea_X, 0x19);
                    unsigned len = mem.get(MemArea_Y, 0x1df6);
                    printf("SOC %06x %u\n", status, len);
                    if ((status & 10) != 2 || len < 5 || len > 0x4ee) return 21;
                    mem.set(MemArea_Y, 0x1907+len, 0x7e);
                    return 0;
                };
                if (int error = receive(soc)) return error;
                if (!runTo(remote ? 0x51ff : xenos ? 0x50c7 : 0x4f15,
                           remote ? 0x5257 : xenos ? 0x50f3 : 0x4f47)) return 22;
                if (mem.get(MemArea_X,0x10) & 512) return 23;
                // Report only fields written by the receiving firmware.
                printf("PARSED");
                if (remote) {
                    for (unsigned baseAddr : {0x1599, 0x15ba}) {
                        unsigned count = mem.get(MemArea_X, baseAddr);
                        if (count > 32) return 25;
                        for (unsigned k=0; k<=count; ++k)
                            printf(" %06x", mem.get(MemArea_X, baseAddr+k));
                    }
                    printf(" %06x", mem.get(MemArea_X, 0x1679));
                } else {
                    for (unsigned addr : {0x3044, 0x3045, 0x3046, 0x3067, 0x3068, 0x3073})
                        printf(" %06x", mem.get(MemArea_X, addr));
                }
                puts("");
                if (remote && !transmit()) return 24;

                // RQ jobs: TX scheduler and builder exit, RX parser and exit.
                struct Job { unsigned tx, end, rx, stop, code; const char* name; };
                const Job award[] = {
                    {0x478e,0x47c7,0x5110,0x5138,0x82,"OUPDATE"},
                    {0x47c9,0x4873,0x515f,0x5240,0x84,"OPRM"},
                    {0x499f,0x49cb,0x5386,0x53aa,0x85,"OTA"},
                    {0x49e2,0x4b19,0x5498,0x5525,0x83,"OMSG1"},
                    {0x4b1b,0x4c47,0,0,0x86,"OTPS"},
                    {0x4c4e,0x4cf8,0x5554,0x55eb,0x87,"OPMS"},
                    {0x4cfa,0x4d36,0xb4d9,0xb514,0x88,"OPMD"},
                };
                const Job planet[] = {
                    {0x4981,0x49b3,0x5336,0x535c,0x82,"OUPDATE"},
                    {0x49b5,0x4a5d,0x537f,0x545f,0x84,"OPRM"},
                    {0x4b83,0x4bad,0x5590,0x55b3,0x85,"OTA"},
                    {0x4bc4,0x4cf9,0x5688,0x5714,0x83,"OMSG1"},
                    {0x4cfb,0x4e25,0,0,0x86,"OTPS"},
                    {0x4e2c,0x4ed0,0x573b,0x57d1,0x87,"OPMS"},
                    {0x4ed2,0x4f0b,0xb5bb,0xb5f6,0x88,"OPMD"},
                };
                const Job awardRT[] = {
                    {0x4d4f,0x4d84,0x55fd,0x5645,2,"RUPDATE"},
                    {0x4d89,0x4e13,0x5675,0x5749,4,"RPRM"},
                    {0x4ec2,0x4efe,0x58df,0x58fb,5,"RTA"},
                    {0x4f7d,0x5074,0x5932,0x59f6,3,"RMSG2"},
                    {0x5075,0x5082,0x5bb7,0x5c12,6,"RTPSACK"},
                    {0x5083,0x5121,0x5c2b,0x5cd9,7,"RPMS"},
                    {0x5122,0x516a,0xbaf3,0xbb22,8,"RPMD"},
                };
                const Job* jobs = remote ? awardRT : xenos ? planet : award;
                mem.set(MemArea_X, 0x1567, 0);
                const unsigned clock = remote ? 0x39f : xenos ? 0x341 : 0x39d;
                const unsigned rxTick = remote ? 0x38f : xenos ? 0x331 : 0x38d;
                const unsigned txTick = remote ? 0x4173 : xenos ? 0x464f : 0x444e;
                const unsigned retire = remote ? 0x5c3 : xenos ? 0x562 : 0x5c1;
                auto tick = [&]() {
                    return mem.get(MemArea_X,0x20)==1 && runTo(clock,clock+7);
                };
                // Service the posted background task, then its RX completion
                // callback. The line model stands in for the hardware setup
                // task (bit 8), so only its guest retirement code runs.
                auto complete = [&](unsigned bit) {
                    if (mem.get(MemArea_X,0x1d)!=(1u<<bit)) return false;
                    unsigned task = mem.get(MemArea_X,0x2d);
                    if (!runTo(bit==8 ? retire : task,retire+12)) return false;
                    return runTo(rxTick+2,rxTick+4) && tick();
                };
                auto beginPmd = [&]() {
                    // Earlier jobs ran individually. Retire their pending TX
                    // and use the firmware's training entry and table walker
                    // to consume those slots without repeating their handlers.
                    const unsigned start = remote ? 0x3f58 : xenos ? 0x3b7f : 0x3b66;
                    const unsigned dispatch = xenos ? 0x2db : 0x337;
                    const unsigned expectPmd = remote ? 0xbbf5 : xenos ? 0x58b0 : 0x56d5;
                    const unsigned txDone = remote ? 0x3c1 : xenos ? 0x363 : 0x3bf;
                    mem.set(MemArea_X,0x1f,0);
                    if (!runTo(start,start+7) || !runTo(txDone,txDone+1) ||
                        !runTo(retire,retire+12)) return false;
                    for (unsigned n=0; n<128; ++n) {
                        if (!runTo(dispatch,dispatch+9)) return false;
                        unsigned cursor = mem.get(MemArea_X,0x2a);
                        if (cursor<2 || cursor>=0x20000) return false;
                        if (mem.get(MemArea_P,cursor-2)!=expectPmd) continue;
                        // Resume the indirect jump, arm RQ, and enter its
                        // valid-frame branch after the guest HDLC/FCS check.
                        if (!runTo(dispatch+9,remote ? 0xbbf8 : xenos ? 0x58b5 : 0x56dd) ||
                            !tick() || !runTo(remote ? 0xb992 : xenos ? 0xb45e : 0xb378,
                                              remote ? 0xba7b : xenos ? 0xb543 : 0xb461))
                            return false;
                        return complete(11);
                    }
                    return false;
                };
                auto sendJob = [&](const Job& job) {
                    if (!runTo(job.tx, job.tx+4)) return false;
                    unsigned task = mem.get(MemArea_Y, 0x16);
                    if (!runTo(task, job.end)) return false;
                    mem.set(MemArea_X, 0x1568, 1);
                    mem.set(MemArea_X, 0x156a, 1000);
                    // Let the RQ scheduler compute the segment count and reset offsets.
                    unsigned splitTask = remote ? 0xba4d : xenos ? 0xb515 : 0xb433;
                    if (!runTo(splitTask, splitTask+14) ||
                        mem.get(MemArea_X, 0x1569) != 1) return false;
                    if (!runTo(remote ? 0xbc1e : xenos ? 0xb6ee : 0xb60e,
                               remote ? 0xbc26 : xenos ? 0xb6f4 : 0xb616)) return false;
                    return emit(job.name, task);
                };
                auto ack = [&](bool fromRemote) {
                    unsigned start = fromRemote ? 0x4eff : xenos ? 0x4a64 : 0x487a;
                    if (!runTo(start,start+4)) return false;
                    unsigned task = mem.get(MemArea_Y,0x16);
                    if (!runTo(task,fromRemote ? 0x4f35 : xenos ? 0x4a98 : 0x48b4)) return false;
                    return emit(fromRemote ? "RACK" : "OACK",task);
                };
                auto header = [&](unsigned index, unsigned code) {
                    return mem.get(MemArea_Y,0x1907)==index &&
                           mem.get(MemArea_Y,0x1908)==0x11 && mem.get(MemArea_Y,0x1909)==code;
                };
                // Award receive allocation: OT P:25fd (upstream), RT P:2595
                // (downstream). The MEDLEY job (OT P:53ca, RT P:5b3d) posts it
                // once the channel estimate is complete; the replay skips that
                // job, so service the task before the endpoint sends its PMS
                // when the bench has supplied the estimator's SNR at Y:100 and
                // the receive band plan (upstream block X:7f42 on the OT,
                // downstream block X:7f52 on the RT).
                // The replayed training messages reuse Y:100 after the image
                // loads (all of the OT's upstream words, the first 13 of the
                // RT's downstream ones), so supply the estimator's words again
                // where its job completes, one per receive band tone.
                auto restoreEstimate = [&]() {
                    const unsigned tones = mem.get(MemArea_X,remote ? 0x7f5e : 0x7f50);
                    for (unsigned k=0;k<tones;++k) {
                        auto word = estimatorWords.find(0x100+k);
                        if (word == estimatorWords.end()) return false;
                        mem.set(MemArea_Y,0x100+k,word->second);
                    }
                    return true;
                };
                // Call a guest subroutine through a JSR in scratch program
                // memory and run until it returns.
                auto callGuest = [&](unsigned routine) {
                    constexpr unsigned scratch = 0x1ff00;
                    if (program.count(scratch) || program.count(scratch+1)) return false;
                    mem.set(MemArea_P,scratch,0x0bf080);
                    mem.set(MemArea_P,scratch+1,routine);
                    for (unsigned k=0;k<3;++k) program.insert(scratch+k);
                    const bool done = runTo(scratch,scratch+2);
                    for (unsigned k=0;k<3;++k) program.erase(scratch+k);
                    return done;
                };
                // The channel analysis handler's job (OT P:5409 -> P:5425,
                // RT P:5b51 -> P:5b67) evaluates the far end's MEDLEY PSD at
                // each receive tone into X:100, the receive gains into Y:100,
                // and sums them into the far-end ACTATP (OT X:6da2 upstream,
                // RT X:6da1 downstream). It walks the receive band list (OT
                // X:16b9, RT X:16b4), which the replay never builds from the
                // band plan (OT P:6597, RT P:6ad3). The firmware runs it
                // during channel analysis; the runner runs it once the
                // allocator has assigned the gains (G.993.2 11.4.1.1.8) and
                // no longer needs the estimate at Y:100.
                auto farEndPower = [&]() {
                    return callGuest(remote ? 0x6ad3 : 0x6597) &&
                        (remote ? runTo(0x5b67,0x5b9e) : runTo(0x5425,0x545b));
                };
                auto allocate = [&]() {
                    constexpr unsigned scratch = 0x1ff00;
                    if (!restoreEstimate()) return false;
                    if (program.count(scratch) || program.count(scratch+1)) return false;
                    // The replay skips the state step P:3ffb that sets X:10
                    // bit 2, the quadrant scrambler (G.993.2 10.5.1, reset
                    // mode for Sync). With it the allocator also chooses the
                    // framing itself (P:23da) and builds the scrambled Sync
                    // patterns (P:7891).
                    mem.set(MemArea_X,0x10,mem.get(MemArea_X,0x10)|4);
                    mem.set(MemArea_P,scratch,0x0bf080);
                    mem.set(MemArea_P,scratch+1,remote ? 0x2595 : 0x25fd);
                    program.insert(scratch);
                    program.insert(scratch+1);
                    program.insert(scratch+2);
                    const bool done = runTo(scratch,scratch+2);
                    for (unsigned k=0;k<3;++k) program.erase(scratch+k);
                    if (!done) return false;
                    // The RT keeps its receive table after the upstream one
                    // (0x183c + X:3287) and its order after the upstream
                    // order (X:283c = 0x283d + (X:3287+1)/2).
                    const unsigned count = mem.get(MemArea_X,remote ? 0x3295 : 0x3287);
                    const unsigned table = remote ? 0x183c+mem.get(MemArea_X,0x3287) : 0x183c;
                    const unsigned order = remote ? mem.get(MemArea_X,0x283c) : 0x283d;
                    const unsigned loaded = remote ? 0x430b : 0x428b;
                    if (mem.get(MemArea_X,0x183a)!=table || !count || count>284 ||
                        mem.get(MemArea_X,remote ? 0x7f5e : 0x7f50)!=count ||
                        order!=0x283d+(remote ? (mem.get(MemArea_X,0x3287)+1)/2 : 0)) return false;
                    printf("LOADED %x %x",mem.get(MemArea_X,loaded),mem.get(MemArea_X,loaded+1));
                    for (unsigned k=0;k<count;++k) printf(" %x",mem.get(MemArea_X,table+k));
                    for (unsigned k=0;k<(count+1)/2;++k) printf(" %x",mem.get(MemArea_X,order+k));
                    puts("");
                    // The framing the allocator chose (P:23da/P:2285) in
                    // the record at X:3461: B0 B1 T G F M L R block D.
                    printf("FRAMING");
                    for (unsigned offset : {30,31,22,23,58,24,47,27,32,33})
                        printf(" %x",mem.get(MemArea_X,0x3461+offset));
                    puts("");
                    return true;
                };
                // Commit the Sync detector tables the allocation staged at
                // X:406d, as the SHOWTIME entry does (P:755c-755e), after
                // its loss-of-signal thresholds (P:7545 -> P:799c: energy
                // X:3b2b and persistence X:3b32 for the P:3989 monitor).
                auto commitDetector = [&]() {
                    // Boot line init (P:3246-3251) uploads an identity tone map
                    // (i<<8) to 0x120000 and Y:100 to 0x120c00. The runner
                    // enters after boot, so both banks get the identity map.
                    for (TWord k=0;k<0xc00;++k) {
                        lineMemory.words[0x120000+k]=k<<8;
                        lineMemory.words[0x120c00+k]=k<<8;
                    }
                    // The tone map fetch (OT P:7964, RT P:7e8a) waits (OT
                    // P:797a, RT P:7ea0) for the line service to run its job
                    // (OT P:349c, RT P:34f1; X:17 bit 11); call the job there.
                    // The RT's tables sit one word above the OT's: count
                    // X:4061 staged at X:406e, thresholds via P:7ec2.
                    constexpr unsigned scratch = 0x1ff00;
                    const unsigned spin = remote ? 0x7ea0 : 0x797a;
                    if (program.count(scratch) || mem.get(MemArea_P,spin)!=0x0c97ab ||
                        mem.get(MemArea_P,spin+1)!=0) return false;
                    const TWord saved[] = {0x0c97ab,0};
                    const TWord code[] = {0x0bf080,remote ? 0x7ec2u : 0x799cu,
                                          0x0bf080,remote ? 0x7e8au : 0x7964u,
                                          0x0bf080,remote ? 0x7eb9u : 0x7993u};
                    constexpr unsigned words = sizeof(code)/sizeof(code[0]);
                    mem.set(MemArea_P,spin,0x0bf080);
                    mem.set(MemArea_P,spin+1,remote ? 0x34f1 : 0x349c);
                    for (unsigned k=0;k<words;++k) {
                        mem.set(MemArea_P,scratch+k,code[k]);
                        program.insert(scratch+k);
                    }
                    program.insert(scratch+words);
                    // P:349c reads the map with dual X/Y moves, which reach
                    // the line port through the memory bus (as in OLR mode).
                    const auto busConfig=cpu.getJit().getConfig();
                    auto wide=busConfig;
                    wide.externalBusEnd=0xfffffe;
                    cpu.getJit().setConfig(wide);
                    const bool done = runTo(scratch,scratch+words);
                    cpu.getJit().setConfig(busConfig);
                    for (unsigned k=0;k<=words;++k) program.erase(scratch+k);
                    mem.set(MemArea_P,spin,saved[0]);
                    mem.set(MemArea_P,spin+1,saved[1]);
                    const unsigned tones = remote ? 0x4061 : 0x4060;
                    return done && mem.get(MemArea_X,remote ? 0x3b2f : 0x3b32) &&
                        mem.get(MemArea_X,tones) &&
                        mem.get(MemArea_X,tones)==mem.get(MemArea_X,tones+0xd) &&
                        !(mem.get(MemArea_X,0x17)&0x800);
                };
                // The Award RT's test parameters (G.993.2 11.4.1), which it
                // reports in PMD Test Parameter Block Read ACKs (P:a1cf:
                // Hlog X:736a, QLN X:756a, SNR X:7615). The replay skips the
                // training jobs that prepare them, so run their own code:
                // - the line start's reset of the three arrays to their
                //   invalid codes (P:82c6 -> P:1262 -> P:127d);
                // - the channel estimator's SNR at Y:100 (restoreEstimate);
                // - the band setup jobs' group sizes (P:53fc-5410 and
                //   P:5422-5436, through P:129e): G and log2 G per test
                //   parameter from the highest tone, at X:6f36 and X:3b9e;
                // - the channel estimator's tail (P:7874-7896), which packs
                //   its SNR at Y:100 into the per-tone words at X:5c00;
                // - the channel analysis handler's X:13 bit 22 (P:5b5f).
                //   The SHOWTIME idle task (P:694d -> P:0f10) then turns the
                //   estimator's half of X:5c00 (low 12 bits, log2 power in
                //   1/16 steps, chosen by X:10 bit 13) into the per-group
                //   SNR at X:7615 (P:0f82).
                auto prepareTestParameters = [&]() {
                    return restoreEstimate() && callGuest(0x127d) && runTo(0x53fc,0x5410) &&
                        runTo(0x5422,0x5436) && runTo(0x7874,0x7896);
                };
                const bool guestLoading = !xenos && mem.get(MemArea_X,remote ? 0x7f5e : 0x7f50);
                size_t next = 1;
                for (unsigned i=0; i<sizeof(award)/sizeof(Job); ++i) {
                    const auto& job = jobs[i];
                    // The OT's SHOWTIME entry builds its band tables and the
                    // per-direction band counts Y:205d-2060 (P:7560 -> P:917c),
                    // which size the Single Read ACK's LATN, SATN and SNRM.
                    if (guestLoading && !remote && i==5 &&
                        (!allocate() || !farEndPower() || !commitDetector() || !callGuest(0x917c)))
                        return 53;
                    if ((remote && i==2) || (!remote && i==3)) {
                        if (inputs.size()==next) return 0;
                        if (int error=receive(inputs[next++])) return error;
                        if (!header(remote ? 3 : 2,remote ? 0 : 0x80) ||
                            mem.get(MemArea_Y,0x1df6)!=5) return 40;
                    }
                    // Training starts with R-TA-UPDATE. RQ indices restart per phase.
                    if (i==2 || i==3) mem.set(MemArea_X,0x1567,0);
                    bool firstSender = remote == (i==2);
                    if (firstSender && !sendJob(job)) return 26;
                    if (inputs.size()<=next) return 0;
                    if (int error = receive(inputs[next++])) return error;
                    if (!header(i<2 ? i+1 : i==2 ? 1 : i-2, job.code)) return 27;
                    if (i==6) {
                        if (!beginPmd() || mem.get(MemArea_X,0x2d)!=job.rx ||
                            !complete(22)) return 47;
                        if (remote) {
                            // RT installs a 1024-symbol accumulation callback.
                            for (int k=0;k<=1024 && !mem.get(MemArea_X,0x20);++k)
                                if (!runTo(rxTick,rxTick+4)) return 48;
                            if (!tick()) return 49;
                        }
                        if (!complete(11) || !complete(8)) return 50;
                        if (remote && (!runTo(txTick,txTick+8) || !tick() || !tick())) return 51;
                    } else {
                        mem.set(MemArea_X, 0x1578, 1);
                        mem.set(MemArea_X, 0x1579, 1);
                        mem.set(MemArea_X, 0x157b, 0);
                        if (!runTo(remote ? 0xba98 : xenos ? 0xb560 : 0xb47e,
                                   remote ? 0xbaf2 : xenos ? 0xb5ba : 0xb4d8)) return 28;
                        if (job.rx && !runTo(job.rx, job.stop)) return 29;
                    }
                    unsigned length = mem.get(MemArea_X,0x157e);
                    unsigned used = mem.get(MemArea_X,0x157f);
                    printf("RXJOB %02x %x %x %x\n",job.code,mem.get(MemArea_X,0x10),length,used);
                    if (mem.get(MemArea_X,0x10) & 512) return 30;
                    if (!job.rx ? length != 1 : length != used && !(job.code==0x87 && length==used+1))
                        return 32;
                    if (i==0) {
                        unsigned first = remote ? 0x16bd : 0x3075;
                        printf("UPDATED");
                        for (unsigned k=0; k<(remote ? 5u : 4u); ++k)
                            printf(" %06x", mem.get(MemArea_X, first+k));
                        puts("");
                    }
                    if (i==6 && remote) {
                        // The final R-PMD segment releases the RT receive timer.
                        unsigned task = mem.get(MemArea_Y,0x16);
                        if (task!=0x5127 || !runTo(task,job.end) || !runTo(rxTick+2,rxTick+4) ||
                            !runTo(txTick,txTick+8) || mem.get(MemArea_Y,0x16)!=0xbc1e || !runTo(0xbc1e,0xbc26) ||
                            !emit(job.name,task) || !runTo(0xbc2a,0xbc35)) return 52;
                    } else {
                        // The RT allocates after parsing O-PMS, which also
                        // writes the framing record at X:3461.
                        // The SHOWTIME entry then builds the test parameter
                        // band tables (P:7a98 -> P:98d0).
                        if (guestLoading && remote && i==5 &&
                            (!prepareTestParameters() || !allocate() || !farEndPower() || !commitDetector() ||
                             !callGuest(0x98d0)))
                            return 53;
                        // Ask the idle task for the SNR refresh (see above).
                        if (guestLoading && remote && i==5)
                            mem.set(MemArea_X,0x13,mem.get(MemArea_X,0x13)|0x400000);
                        if (!firstSender && !sendJob(job)) return 31;
                    }
                    if (i==1 && !remote && !ack(false)) return 41;
                    if (i==2 && remote && !ack(true)) return 42;
                    if (inputs.size()==next && !advance) return 0;
                }
                // Once the PMD messages are through, each endpoint has the
                // gains of its own transmit direction and computes its
                // near-end ACTATP (RT job P:5cea into X:6da2 upstream, OT job
                // P:5600 into X:6da1 downstream), as its channel analysis
                // does. Both walk the transmit band list (RT X:16b9, OT
                // X:16b4), which the replay never builds from the band plan
                // (RT P:6aa7, OT P:65c3).
                if (guestLoading && (remote ? !callGuest(0x6aa7) || !runTo(0x5cea,0x5cf9)
                                            : !callGuest(0x65c3) || !runTo(0x5600,0x560f)))
                    return 53;
                // Read back the actual peer framing, gains and order before
                // enabling the hardware symbol clock.
                printf("PATH");
                for (unsigned offset : {30,31,22,23,58,24,47,27,32,33})
                    printf(" %x",mem.get(MemArea_X,0x33b3+offset));
                puts("");
                unsigned count = mem.get(MemArea_X,remote ? 0x3287 : 0x3295);
                if (!count || count>284) return 43;
                unsigned gains = remote ? 0x183c : mem.get(MemArea_X,0x183b);
                unsigned order = remote ? 0x283d : mem.get(MemArea_X,0x283c);
                if (gains+count>0x20000 || order+count>0x20000) return 44;
                printf("TABLE");
                for (unsigned k=0;k<count;++k) printf(" %x",mem.get(MemArea_X,gains+k));
                for (unsigned k=0;k<(count+1)/2;++k) printf(" %x",mem.get(MemArea_X,order+k));
                puts("");
                if (!tick()) return 33;
                auto syncTx = [&]() {
                    if (remote) {
                        if (mem.get(MemArea_X,0x28)!=0x4b41) return false;
                        for (int k=0;k<32;++k)
                            if (!runTo(txTick,txTick+10)) return false;
                    }
                    printf("SYNC ");
                    for (int k=0; k<16; ++k) {
                        if (!runTo(txTick, txTick+10)) return false;
                        if (k<15) printf("%x",(mem.get(MemArea_X,1)>>4)&3);
                    }
                    puts("");
                    return true;
                };
                if (!remote && !syncTx()) return 36;
                if (inputs.size()==next) return 0;
                const auto& sync = inputs[next];
                if (sync.size()!=16 || sync.find_first_not_of("03")!=std::string::npos) return 37;
                if (mem.get(MemArea_X,0x10)&8) return 45;
                for (int k=0; k<15; ++k) {
                    decision = sync[k]=='3' ? 0xffff : 0;
                    if (!runTo(rxTick,rxTick+2)) return 38;
                }
                decision = -1;
                if (!(mem.get(MemArea_X,0x10)&8)) return 39;
                if (!runTo(rxTick+2,rxTick+4) || mem.get(MemArea_X,0x20)!=1) return 34;
                if (remote && !syncTx()) return 36;
                if (!runTo(clock,clock+7)) return 35;
                if (!runTo(rxTick,rxTick+4)) return 46;
                printf("STATE %x %x %x %x %x %x %x\n",mem.get(MemArea_X,0x6c6c),
                       mem.get(MemArea_X,0x6c35),mem.get(MemArea_X,0x14),mem.get(MemArea_Y,0x1e2c),
                       mem.get(MemArea_X,0x20),mem.get(MemArea_X,0x21),mem.get(MemArea_X,0x22));
                if (streaming) {
                    // Scheduled training bypassed boot. Run the guest stack,
                    // message callback and periodic maintenance initializers.
                    unsigned message = remote ? 0x68b9 : xenos ? 0x6508 : 0x63b9;
                    unsigned maintenance = remote ? 0x68f6 : xenos ? 0x653a : 0x63ee;
                    unsigned priorityInit=message+(xenos ? 1 : 4);
                    if (!runTo(0x14a,0x14c) ||
                        !runTo(message,priorityInit) ||
                        !runTo(maintenance,maintenance+19)) return 54;
                    // Single line, no other registered board services.
                    mem.set(MemArea_X,xenos ? 0x3bd1 : 0x3bc4,1);
                    for (unsigned addr : {0x24,0x25,0x27})
                        if ((addr!=0x24 || !extension) && !mem.get(MemArea_X,addr))
                            mem.set(MemArea_X,addr,remote ? 0x3c5 : xenos ? 0x367 : 0x3c3);
                    unsigned rings = remote ? 0x31df : xenos ? 0x31a5 : 0x3182;
                    unsigned source = remote ? 0x68c8 : xenos ? 0x6514 : 0x63c8;
                    if (!runTo(rings,rings+21) || !runTo(source,source+6)) return 63;
                    Overhead link(mem,remote,xenos,gains,count);
#ifdef META_PTM_RTL
                    if (rtl) {
                        // The loading model supplies raw RX fields. Select the RX
                        // path in R4 and reuse the guest framing arithmetic.
                        // Run both complete packers and line initializers.
                        unsigned txReady=remote ? 0x1b69 : xenos ? 0x1be1 : 0x1bb9;
                        unsigned rxReady=remote ? 0x1bc0 : xenos ? 0x1c31 : 0x1c09;
                        auto pack=remote ? 0x1b0e : xenos ? 0x1b7f : 0x1b57;
                        unsigned selectRx=remote ? 0x16c0 : xenos ? 0x1731 : 0x1709;
                        unsigned derive=remote ? 0x21ca : xenos ? 0x2216 : 0x21ee;
                        if (!runTo(selectRx,selectRx+2) || !runTo(derive,derive+30) ||
                            !runTo(pack,pack+28) || !runTo(pack+29,pack+51)) return 71;
                        unsigned txSetup=remote ? 0x1b42 : xenos ? 0x1bb3 : 0x1b8b;
                        unsigned rxSetup=remote ? 0x1b6c : xenos ? 0x1be4 : 0x1bbc;
                        if (!runTo(txSetup,txReady+2) || !runTo(rxSetup,rxReady+2)) return 69;
                        // Use the packaged initial 4000-symbol interval for reload.
                        unsigned timer=xenos ? 0x7f48 : 0x7f3f;
                        mem.set(MemArea_X,timer+0x23,mem.get(MemArea_X,timer));
                        if (!mem.get(MemArea_X,0x23))
                            mem.set(MemArea_X,0x23,remote ? 0x3c5 : xenos ? 0x367 : 0x3c3);
                        if (!board.port->ready()) return 72;
                        board.port->describe();
                        unsigned base=mem.get(MemArea_X,0x6c0b)&0xffff;
                        // Monitor the JSR following the register-save call in vector 28.
                        return symbolClock(cpu,txTick,rxTick,link,board.port,0,
                                           base+(remote ? 28 : 0)+13,xenos ? 0x28b : 0x2a9,priorityInit,count,
                                           !remote && !xenos,xenos ? 0 : remote ? 0x4061 : 0x4060);
                    }
#endif
                    if (!extension) {
                        unsigned call = remote ? 0x6f8b : xenos ? 0x6bc6 : 0x6ab5;
                        return symbolClock(cpu,txTick,rxTick,link,static_cast<Ptm*>(nullptr),call);
                    }
                    // Reserve the unused board callback and unmapped program
                    // space for the PTM extension. Leave package words intact.
                    if (program.lower_bound(Ptm::entry)!=program.end()) return 64;
                    Ptm ptm(mem);
                    if (!ptm.install(remote,xenos)) return 64;
                    return symbolClock(cpu,txTick,rxTick,link,&ptm);
                }
            }
            return 0;
        }
        cpu.execInterpreter();
    }
    return 5;
}
