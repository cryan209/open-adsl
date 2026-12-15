"""Strict initial ADSP-218x instruction subset, without modeled peripherals."""
from eagle_image import inspect, usb_image
from pathlib import Path
import argparse
import sys

def execute(pm, dm, limit=100):
    registers=[[0]*16 for _ in range(4)]
    pc=0
    stack=[]
    mf=0
    go=0
    integer=0
    astat=0
    interrupts=True
    for step in range(limit):
        if pc not in pm:
            print(f'STOP unmapped P:{pc:04x}')
            break
        a,op=pc,pm[pc]
        pc+=1
        print(f'{step:03d} P:{a:04x} {op:06x}',end=' ')
        top=op>>16
        addr=(op>>4)&0x3fff
        reg=op&15
        group=(op>>18)&3
        def wrdm(addr,v):
            if addr>=0x3fe0:
                raise ValueError(f'unmodeled internal-register write DM:{addr:04x}={v:04x}')
            dm[addr]=v
            print(f'DM:{addr:04x}={v:04x}')
        try:
            if top==0xc and not op&0xcfF3:
                if op&8:
                    go=int(bool(op&4))
                if op&0x2000:
                    integer=int(bool(op&0x1000))
                print(f'MODE go={go} integer={integer}')
            elif op in (0x040040,0x040060):
                interrupts=bool(op&0x20)
                print(f"interrupts={int(interrupts)}")
            elif 0x18<=top<=0x1f and reg==15:
                if top>=0x1c:
                    stack.append(pc)
                pc=addr
                print(f'{"CALL" if top>=0x1c else "JUMP"} P:{pc:04x}')
            elif op==0x0a000f:
                pc=stack.pop()
                print(f'RTS P:{pc:04x}')
            elif 0x30<=top<=0x4f and (top>=0x40 or group in (0,1,2) or reg in (3,4)):
                value=(op>>4)&0xffff if top>=0x40 else (addr if addr<0x2000 else addr|0xc000)
                group=0 if top>=0x40 else group
                registers[group][reg]=value
                print(f'R{group}:{reg}={value:04x}')
            elif top==0x0d and not op&0xf000:
                sg=(op>>8)&3
                dg=(op>>10)&3
                dest=(op>>4)&15
                if sg==3 and reg==15:
                    v=stack.pop()
                elif sg==3 and reg not in (0,3,4,7):
                    raise ValueError(f'unmodeled special register read {reg}')
                elif sg==3 and reg==0:
                    v=astat
                else:
                    v=registers[sg][reg]
                if dg==3 and dest==15:
                    stack.append(v&0x3fff)
                elif dg==3 and dest not in (3,4,7):
                    raise ValueError(f'unmodeled special register write {dest}')
                else:
                    registers[dg][dest]=v
                print(f'R{dg}:{dest}={v:04x} from R{sg}:{reg}')
            elif top==0x0b and op&0x1f==15:
                pc=registers[2][(op>>6)&3]&0x3fff
                print(f'JUMP indirect P:{pc:04x}')
            elif top==0x78 and op&0x03e000==0:
                ix=(op>>2)&3
                if registers[2][8+ix]: raise ValueError('unmodeled circular DAG')
                wrdm(registers[2][ix]&0x3fff,registers[0][(op>>4)&15])
                registers[2][ix]=(registers[2][ix]+registers[2][4+(op&3)])&0x3fff
            elif top in (0x22,0x23) and (op&0x1f)==0x0f and ((op>>13)&31)==28:
                x=registers[0][(0,1,10,11,12,13,14,15)[(op>>8)&7]]
                ysel=(op>>11)&3
                if ysel==2:
                    raise ValueError('unmodeled AF read')
                y=0 if ysel==3 else registers[0][4+ysel]
                v=x&y
                registers[0][10]=v
                astat=(astat&~15)|int(v==0)|(2 if v&0x8000 else 0)
                print(f'AR=AX&AY={v:04x}')
            elif op==0x24980f: # MF = 0 (multiply by constant Y=0)
                mf=0
                print('MF=0')
            elif 0x90<=top<=0x9f and group in (0,1,2):
                wrdm(addr,registers[group][reg])
            elif op==0x7a3801: # AR=0 plus DM(I4,M5)=AX0
                if registers[2][8]: raise ValueError('unmodeled circular DAG')
                wrdm(registers[2][0]&0x3fff,registers[0][0])
                registers[2][0]=(registers[2][0]+registers[2][5])&0x3fff
                registers[0][10]=0
                astat=1
            else:
                raise ValueError(f'unsupported instruction {op:06x}')
        except ValueError as e:
            print('STOP',e)
            return a,op
    return None

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dsp', help='Local DSPep.bin or DSP9p.bin')
    parser.add_argument('--usb', help='Optional local eagleI.fw/adi930.fw')
    parser.add_argument('--steps',type=int,default=128)
    args=parser.parse_args()
    if not 1<=args.steps<=100_000:
        parser.error('--steps must be 1..100000')
    if args.usb:
        crc,blocks=usb_image(Path(args.usb).read_bytes())
        print(f'USB CRC={crc:08x} writes={len(blocks)} bytes={sum(len(b) for _,b in blocks)}')
    execute(*inspect(args.dsp),limit=args.steps)

if __name__=='__main__':
    main()
