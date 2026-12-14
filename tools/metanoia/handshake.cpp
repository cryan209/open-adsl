#include "dsp56kEmu/dsp.h"
#include "dsp56kEmu/peripherals.h"
#include <cstdio>
#include <set>
#include <string>
#include <vector>
using namespace dsp56k;

int main(int argc, char** argv) {
    static DefaultMemoryValidator validator;
    static Memory mem(validator, 0x20000, 0x20000, 0x20000);
    static PeripheralsNop x, y;
    static DSP cpu(mem, &x, &y);
    const EMemArea spaces[] = {MemArea_P, MemArea_X, MemArea_Y};
    std::set<unsigned> program;
    unsigned a, v;
    while (scanf("%x%x", &a, &v) == 2) {
        if (a >> 22 >= 3 || (a & 0x3fffff) >= 0x20000 || v > 0xffffff) return 1;
        if (a < 0x20000) program.insert(a);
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
                size_t next = 1;
                for (unsigned i=0; i<sizeof(award)/sizeof(Job); ++i) {
                    const auto& job = jobs[i];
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
                    mem.set(MemArea_X, 0x1578, 1);
                    mem.set(MemArea_X, 0x1579, 1);
                    mem.set(MemArea_X, 0x157b, 0);
                    if (!runTo(remote ? 0xba98 : xenos ? 0xb560 : 0xb47e,
                               remote ? 0xbaf2 : xenos ? 0xb5ba : 0xb4d8)) return 28;
                    if (job.rx && !runTo(job.rx, job.stop)) return 29;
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
                    if (!firstSender && !sendJob(job)) return 31;
                    if (i==1 && !remote && !ack(false)) return 41;
                    if (i==2 && remote && !ack(true)) return 42;
                    if (inputs.size()==next && !advance) return 0;
                }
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
                // Resume at the post-PMD receive scheduler. The OT table
                // starts SYNCHRO 6. The RT detector schedules its reply only
                // after the first part of O-P-SYNCHRO 6 matches.
                unsigned clock = remote ? 0x39f : xenos ? 0x341 : 0x39d;
                unsigned rxTick = remote ? 0x38f : xenos ? 0x331 : 0x38d;
                mem.set(MemArea_X, 0x2d, remote ? 0x694d : xenos ? 0x6585 : 0x643b);
                mem.set(MemArea_X, 0x2a, remote ? 0x4c77 : xenos ? 0x4835 : 0x4632);
                mem.set(MemArea_X, 0x20, 1);
                mem.set(MemArea_X, 0x1f, 0);
                if (!runTo(clock,clock+7)) return 33;
                if (!remote && !runTo(clock,clock+7)) return 33;
                unsigned txTick = remote ? 0x4173 : xenos ? 0x464f : 0x444e;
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
            }
            return 0;
        }
        cpu.execInterpreter();
    }
    return 5;
}
