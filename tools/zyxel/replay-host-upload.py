#!/usr/bin/env python3
"""Replay Zyxel host routines with stubbed DSP I/O; see docs/ZYXEL-HOST-UPLOAD.md."""
from pathlib import Path
from struct import pack, unpack
import unicorn as u
from unicorn import mips_const as r
import sys
root=Path(sys.argv[1])
host=(root/'zyxel-ras-host-mips.bin').read_bytes()
booter=(root/'bcm-atuc-small.bin').read_bytes()
modem=(root/'bcm-atuc-large.bin').read_bytes()
m=u.Uc(u.UC_ARCH_MIPS,u.UC_MODE_MIPS32|u.UC_MODE_BIG_ENDIAN)
m.mem_map(0,0x2000000)
base=0x80020400
def put(a,b):m.mem_write(a&0x1fffffff,b)
def get(a,n):return bytes(m.mem_read(a&0x1fffffff,n))
def w(a,x):put(a,pack('>I',x))
def rw(a):return unpack('>I',get(a,4))[0]
def read(s):return m.reg_read(getattr(r,'UC_MIPS_REG_'+s.upper()))
def reg(s,v):m.reg_write(getattr(r,'UC_MIPS_REG_'+s.upper()),v)
put(base,host)
gp=0x81118000; stk=0x81180000; stop=0x81100000
ctx=0x80f7b388; small=0x81800000; large=0x81900000;desc=0x81A00000;msg=0x81a01000
put(small,booter);put(large,modem)
put(desc,pack('>II',large,len(modem)))
w(gp-0x52d0,desc)
w(ctx+4,2);put(ctx+0x10,b'\1')
low=[];hmi=[];pages=[]; logs=[]
def ret(v=0):
 reg('v0',v)
 reg('pc',read('ra'))
def hook(m,a,n,x):
 a0,a1,a2,a3,t0,t1,t2=[read(s) for s in 'a0 a1 a2 a3 t0 t1 t2'.split()]
 if a==0x8032bc6c:
  assert a0==0xb0200000 and a1==0
  data=get(a3,t0)
  if a2==0x4000: pages.append(data[0])
  elif a2==0: low.append(data)
  else: raise RuntimeError(hex(a2))
  ret()
 elif a==0x80321774:ret(0) # suppress debug/readiness probe; emulate a ready device
 elif a==0x80321bf4:put(a1,bytes(8));ret()
 elif a==0x8032058c:ret(msg)
 elif a==0x803207e4:ret()
 elif a==0x803202b4:ret()
 elif a==0x80027164:
  logs.append(get(a0,160).split(b'\0')[0]);ret()
 elif a==0x80635408:ret()
 elif a==0x80320850:ret(0x1e8) # permit host cap
 elif a==0x800be0d4:ret(0x81a02000)
 elif a==0x800be7d4:ret()
 elif a==0x8063bf44:put(a0,get(a1,a2));ret(a0)
 elif a in (0x80320e70,0x8032087c):
  hmi.append((a1,unpack('>H',get(t2,2))[0],get(a2,a3)))
  if a==0x80320e70:put(t0,bytes(t1))
  else:w(t1,0)
  ret()
 elif a==0x8031fe6c:ret()
 elif a==0x80320828:ret()
 elif a==stop: m.emu_stop()
def run(a,args):
 for s,v in zip(('a0','a1','a2','a3'),args):reg(s,v)
 reg('ra',stop);reg('sp',stk);reg('gp',gp)
 m.emu_start(a,stop,count=4000000)
 assert read('pc')==stop,hex(read('pc'))
 return read('v0')
m.hook_add(u.UC_HOOK_CODE,hook)
assert run(base+0x3013c4,[ctx,0,small,len(booter)])==0
assert pages==[0,1] and list(map(len,low))==[16384,5308]
assert b''.join(low)==booter
print('Booter: pages',pages,'sizes',list(map(len,low)),'byte-for-byte OK')
assert run(base+0x30c408,[0])==0 and rw(ctx+4)==6
print('HMI return/state: 0 6')
assert all(ch==0x200 for ch,_,_ in hmi)
assert [(op,len(data)) for _,op,data in hmi if op!=0x201]==[(0x200,2),(0x202,12)]
data=[b for _,op,b in hmi if op==0x201]
assert list(map(len,data))==[488]*978+[404]
for i,p in enumerate(data):
 assert unpack('>iII',p[:12])==(-1,i*476,len(p)-12)
assert b''.join(p[12:] for p in data)==modem
assert unpack('>iIi',hmi[-1][2])==(-1,len(modem),-2)
print(f'Modem: HMI start {hmi[0][2].hex()}; {len(data)} data records; end {hmi[-1][2].hex()}; byte-for-byte OK')
