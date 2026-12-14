#pragma once
#include "dsp56kEmu/assembler.h"
#include "ptm_source.h"
#include <cstdio>
#include <map>
#include <sstream>
#include <string>

// Board-side DMA adapter. No host PTM encoder, decoder or packet checksum.
class Ptm {
    dsp56k::Memory& mem;
    unsigned words = 0;
    unsigned x(unsigned addr) const { return mem.get(dsp56k::MemArea_X,addr); }
    void set(unsigned addr,unsigned value) { mem.set(dsp56k::MemArea_X,addr,value); }

    // The emulator assembler handles single instructions. Resolve labels
    // in two passes, expanding long jumps via the reserved R6 register.
    bool assemble(unsigned crc) {
        dsp56k::Assembler assembler;
        std::map<std::string,unsigned> labels{{"crc",crc}};
        for (unsigned pass=0; pass<2; ++pass) {
            unsigned pc=entry;
            auto emit = [&](const std::string& instruction) {
                auto code=assembler.assemble(instruction.c_str());
                if (!code.success() || pc+code.wordCount>0xd000) {
                    fprintf(stderr,"PTM assembly failed at %x: %s\n",pc,instruction.c_str());
                    return false;
                }
                for (unsigned i=0;i<code.wordCount;++i,++pc)
                    if (pass) mem.set(dsp56k::MemArea_P,pc,code.word[i]);
                return true;
            };
            std::istringstream source(ptmSource);
            std::string line;
            while (std::getline(source,line)) {
                auto first=line.find_first_not_of(" \t");
                if (first==std::string::npos || line[first]==';') continue;
                line.erase(0,first);
                if (line.back()==':') {
                    if (!pass && !labels.emplace(line.substr(0,line.size()-1),pc).second) return false;
                    continue;
                }
                auto at=line.find('@');
                if (at!=std::string::npos) {
                    auto target=labels.find(line.substr(at+1));
                    if (pass && target==labels.end()) return false;
                    char load[40];
                    snprintf(load,sizeof(load),"move #>$%x,r6",pass ? target->second : entry);
                    if (!emit(load)) return false;
                    line.replace(at,std::string::npos,"(r6)");
                }
                if (!emit(line)) return false;
            }
        }
        return true;
    }

    bool load(unsigned base,const std::string& data) {
        if (data.size()%2 || data.find_first_not_of("0123456789abcdef")!=std::string::npos)
            return false;
        for (size_t i=0;i<data.size();i+=2)
            set(base++,std::stoul(data.substr(i,2),nullptr,16));
        return true;
    }
    std::string read(unsigned addr,unsigned count) const {
        const char* hex="0123456789abcdef";
        std::string out;
        for (unsigned i=0;i<count;++i) {
            unsigned value=x(addr+i);
            if (value>255) return "invalid";
            out+=hex[value>>4];
            out+=hex[value&15];
        }
        return out.empty() ? "-" : out;
    }
public:
    static constexpr unsigned entry=0xc000;
    explicit Ptm(dsp56k::Memory& m) : mem(m) {}
    bool install(bool remote,bool xenos) {
        const unsigned crc=remote ? 0x2f37 : xenos ? 0x2ef7 : 0x2ed4;
        if (x(0x24) || mem.get(dsp56k::MemArea_P,crc)!=0x200043 ||
            mem.get(dsp56k::MemArea_P,crc+2)!=0x8408 || !assemble(crc)) return false;
        // Constant DSP lookup tables for bearer bit order and C(k) parity.
        for (unsigned i=0;i<256;++i) {
            unsigned reversed=0;
            for (unsigned k=0;k<8;++k) reversed=(reversed<<1)|((i>>k)&1);
            set(0xd600+i,reversed);
            set(0xd800+i,255);
        }
        for (unsigned k=0;k<64;++k) {
            unsigned code=k+16;
            code|=__builtin_parity(code)<<7;
            unsigned wire=x(0xd600+code);
            set(0xd700+k,wire);
            set(0xd800+wire,k);
        }
        set(0x24,entry);
        return true;
    }
    bool post(unsigned demand,const std::string& bearer,const std::string& frame) {
        if (demand>4 || bearer.size()>1040 || bearer.size()%130 || !load(0xd100,bearer)) return false;
        if (!frame.empty()) {
            if (!demand || x(0xd002) || frame.size()<128 || frame.size()>3036 ||
                !load(0xe000,frame)) return false;
            set(0xd000,frame.size()/2);
        }
        words=demand;
        set(0xd003,words);
        set(0xd004,bearer.size()/130);
        set(0xd007,0);
        return true;
    }
    bool report() const {
        if (x(0xd003) || x(0xd004) || x(0xd007)>1518) return false;
        printf(" %s %s %u\n",read(0xd400,words*65).c_str(),read(0xf000,x(0xd007)).c_str(),x(0xd008));
        return true;
    }
};
