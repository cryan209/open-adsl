#pragma once
#include "Vptm_device.h"
#include <string>

// Byte strobes only. The RTL owns all field, CRC and frame state.
class RtlPort {
    Vptm_device device;
    std::string wire, delivered, bearer, frame;
    unsigned demand=0;
    bool pending=false, completed=false;

    void tick() {
        device.clk=0;
        device.eval();
        device.clk=1;
        device.eval();
    }
    static void append(std::string& dst,unsigned value) {
        const char* digits="0123456789abcdef";
        dst+=digits[value>>4];
        dst+=digits[value&15];
    }
public:
    RtlPort() {
        device.cfg_we=device.mac_we=device.tx_step=device.rx_step=0;
        device.reset=1;
        tick();
        device.reset=0;
    }
    void configure(bool y,unsigned address,unsigned data) {
        device.cfg_y=y;
        device.cfg_addr=address;
        device.cfg_data=data;
        device.cfg_we=1;
        tick();
        device.cfg_we=0;
    }
    bool ready() const { return device.enabled; }
    void describe() const {
        printf("RTL %x %x %x %x\n",device.tx_bits,device.rx_bits,device.tx_fec,device.rx_fec);
    }
    bool locked() const { return device.locked; }
    bool post(unsigned demand,const std::string& bearer,const std::string& frame) {
        if (demand>4 || bearer.size()>1040 || bearer.size()%130 ||
            (!frame.empty() && (!demand || device.busy || frame.size()<128 ||
                                frame.size()>3036 || frame.size()%2)) ||
            frame.find_first_not_of("0123456789abcdef")!=std::string::npos ||
            bearer.find_first_not_of("0123456789abcdef")!=std::string::npos) return false;
        if (!ready() || pending) return false;
        this->demand=demand;
        this->bearer=bearer;
        this->frame=frame;
        pending=true;
        completed=false;
        return true;
    }
    // Model the end-of-symbol firmware write as the service point.
    void service() {
        if (!pending || !ready()) { completed=false; return; }
        pending=false;
        wire.clear();
        delivered.clear();
        device.mac_we=1;
        for (size_t i=0;i<frame.size();i+=2) {
            device.mac_in=std::stoul(frame.substr(i,2),nullptr,16);
            device.mac_last=i+2==frame.size();
            tick();
        }
        device.mac_we=0;
        device.tx_step=1;
        for (unsigned i=0;i<65*demand;++i) {
            tick();
            append(wire,device.line_out);
        }
        device.tx_step=0;
        device.rx_step=1;
        for (size_t i=0;i<bearer.size();i+=2) {
            device.line_in=std::stoul(bearer.substr(i,2),nullptr,16);
            tick();
            if (!device.valid_frame) continue;
            if (!delivered.empty() || device.length>1518) return;
            for (unsigned j=0;j<device.length;++j) {
                device.mac_addr=j;
                device.eval();
                append(delivered,device.mac_out);
            }
        }
        device.rx_step=0;
        completed=true;
    }
    bool report() const {
        if (pending || !completed || !ready()) return false;
        printf(" %s %s %u\n",wire.empty() ? "-" : wire.c_str(),
               delivered.empty() ? "-" : delivered.c_str(),device.rejects);
        return true;
    }
};
