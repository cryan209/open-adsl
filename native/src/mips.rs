//! A MIPS32 release 1 processor, little-endian, as in the AR7 (4KEc): TLB,
//! exceptions, interrupts and the Count/Compare timer. No FPU: coprocessor 1
//! traps, and Linux emulates it. Caches do nothing.
//!
//! tools/ar7/mips.py owns the memory and the devices. RAM and flash are mapped
//! directly; any other physical address goes to its callback.

const EXC_INT: u32 = 0;
const EXC_MOD: u32 = 1;
const EXC_TLBL: u32 = 2;
const EXC_TLBS: u32 = 3;
const EXC_ADEL: u32 = 4;
const EXC_ADES: u32 = 5;
const EXC_SYS: u32 = 8;
const EXC_BP: u32 = 9;
const EXC_RI: u32 = 10;
const EXC_CPU: u32 = 11;
const EXC_OV: u32 = 12;
const EXC_TR: u32 = 13;
const REFILL: u32 = 0x100; // With TLBL or TLBS: no entry matched.

const INDEX: usize = 0;
const LO0: usize = 2;
const LO1: usize = 3;
const CONTEXT: usize = 4;
const PAGEMASK: usize = 5;
const WIRED: usize = 6;
const BADVADDR: usize = 8;
const COUNT: usize = 9;
const HI: usize = 10;
const COMPARE: usize = 11;
const STATUS: usize = 12;
const CAUSE: usize = 13;
const EPC: usize = 14;
const ERROREPC: usize = 30;

const TLB_SIZE: usize = 16;
const SOFT: usize = 4096;
const NO_PAGE: u32 = 1; // Never a page number shifted left.
const PAGES: usize = 1 << 17; // 512 MB of physical addresses in 4-KB pages.

type Device = extern "C" fn(u32, u32, u32, u32) -> u32;

#[derive(Clone, Copy, Default)]
struct Entry {
    hi: u32,
    mask: u32,
    lo: [u32; 2],
}

#[derive(Clone, Copy)]
struct Soft {
    read: u32, // Page address if mapped, else NO_PAGE.
    write: u32,
    phys: u32,
}

/// The first fields are shared with Python; see mips.py's State.
#[repr(C)]
pub struct Mips {
    r: [u32; 32],
    hi: u32,
    lo: u32,
    pc: u32,
    npc: u32,
    cp0: [u32; 32],
    lines: u32, // Interrupt pins IP2..IP6, as Cause bits 10..14.
    waiting: u32,
    slot: u32, // The next instruction is in a delay slot.
    ratio: u32, // Instructions per Count tick.
    cycles: u64,
    count_at: u64, // `cycles` when Count was cp0[COUNT].
    stop_pc: u32,
    stopped: u32,
    exceptions: [u64; 32],
    last: [u32; 4], // Of the last exception but interrupts and TLB refills: PC, code, BadVAddr, RA.
    idle_pc: u32,   // An instruction of the kernel's idle loop: wait there for an interrupt, once per pass.
    idled: u32,
    // Not shared.
    tlb: [Entry; TLB_SIZE],
    soft: Vec<Soft>,
    pages: Vec<(*mut u8, bool)>,
    device: Device,
    fetch_page: u32,
    fetch_host: *mut u8,
    random: u32,
    timer: u64,
    ll: bool,
}

type R<T> = Result<T, u32>;

impl Mips {
    fn count(&self) -> u32 {
        self.cp0[COUNT].wrapping_add(((self.cycles - self.count_at) / self.ratio as u64) as u32)
    }

    fn rearm(&mut self) {
        let left = self.cp0[COMPARE].wrapping_sub(self.count());
        let left = if left == 0 { 1u64 << 32 } else { left as u64 };
        let whole = (self.cycles - self.count_at) / self.ratio as u64;
        self.timer = self.count_at + (whole + left) * self.ratio as u64;
    }

    fn flush(&mut self) {
        for s in self.soft.iter_mut() {
            *s = Soft { read: NO_PAGE, write: NO_PAGE, phys: 0 };
        }
        self.fetch_page = NO_PAGE;
    }

    fn user(&self) -> bool {
        self.cp0[STATUS] & 0x16 == 0x10
    }

    fn fault(&mut self, va: u32, code: u32) -> u32 {
        self.cp0[BADVADDR] = va;
        if code & 0xff != EXC_ADEL && code & 0xff != EXC_ADES {
            self.cp0[CONTEXT] = self.cp0[CONTEXT] & 0xff80_0000 | (va >> 13) << 4;
            self.cp0[HI] = va & 0xffff_e000 | self.cp0[HI] & 0xff;
        }
        code
    }

    #[inline(always)]
    fn translate(&mut self, va: u32, write: bool) -> R<u32> {
        if va >> 30 == 2 && !self.user() {
            return Ok(va & 0x1fff_ffff);
        }
        let s = &self.soft[(va >> 12) as usize % SOFT];
        if (if write { s.write } else { s.read }) == va & !0xfff {
            return Ok(s.phys | va & 0xfff);
        }
        self.walk(va, write)
    }

    #[cold]
    fn walk(&mut self, va: u32, write: bool) -> R<u32> {
        if va >> 31 == 1 && self.user() {
            return Err(self.fault(va, if write { EXC_ADES } else { EXC_ADEL }));
        }
        let miss = if write { EXC_TLBS } else { EXC_TLBL };
        let asid = self.cp0[HI] & 0xff;
        for e in self.tlb {
            let span = e.mask | 0x1fff;
            if (va ^ e.hi) & !span != 0 || e.lo[0] & e.lo[1] & 1 == 0 && e.hi & 0xff != asid {
                continue;
            }
            let half = (span + 1) >> 1;
            let lo = e.lo[(va & half != 0) as usize];
            if lo & 2 == 0 {
                return Err(self.fault(va, miss));
            }
            if write && lo & 4 == 0 {
                return Err(self.fault(va, EXC_MOD));
            }
            let phys = (lo >> 6 << 12) & !(half - 1) | va & (half - 1);
            // Kernel and user see the same page: kuseg has no other owner.
            let page = va & !0xfff;
            self.soft[(va >> 12) as usize % SOFT] = Soft {
                read: if va >> 31 == 1 { NO_PAGE } else { page },
                write: if lo & 4 != 0 && va >> 31 == 0 { page } else { NO_PAGE },
                phys: phys & !0xfff,
            };
            return Ok(phys);
        }
        Err(self.fault(va, miss | REFILL))
    }

    #[inline(always)]
    fn load(&mut self, va: u32, size: u32) -> R<u32> {
        if va & (size - 1) != 0 {
            return Err(self.fault(va, EXC_ADEL));
        }
        let pa = self.translate(va, false)?;
        if let Some(&(host, _)) = self.pages.get((pa >> 12) as usize) {
            if !host.is_null() {
                // SAFETY: Python keeps each mapped page alive; `pa` is aligned within it.
                unsafe {
                    let p = host.add((pa & 0xfff) as usize);
                    return Ok(match size {
                        1 => *p as u32,
                        2 => (p as *const u16).read_unaligned() as u32,
                        _ => (p as *const u32).read_unaligned(),
                    });
                }
            }
        }
        Ok((self.device)(pa, size, 0, 0))
    }

    #[inline(always)]
    fn store(&mut self, va: u32, size: u32, v: u32) -> R<()> {
        if va & (size - 1) != 0 {
            return Err(self.fault(va, EXC_ADES));
        }
        let pa = self.translate(va, true)?;
        if let Some(&(host, writable)) = self.pages.get((pa >> 12) as usize) {
            if writable {
                // SAFETY: as in load.
                unsafe {
                    let p = host.add((pa & 0xfff) as usize);
                    match size {
                        1 => *p = v as u8,
                        2 => (p as *mut u16).write_unaligned(v as u16),
                        _ => (p as *mut u32).write_unaligned(v),
                    }
                }
                return Ok(());
            }
        }
        (self.device)(pa, size, 1, v);
        Ok(())
    }

    #[inline(always)]
    fn fetch(&mut self, va: u32) -> R<u32> {
        if va & !0xfff == self.fetch_page {
            // SAFETY: `fetch_host` is the mapped page of `fetch_page`.
            return Ok(unsafe { (self.fetch_host.add((va & 0xffc) as usize) as *const u32).read_unaligned() });
        }
        if va & 3 != 0 {
            return Err(self.fault(va, EXC_ADEL));
        }
        let pa = self.translate(va, false)?;
        if let Some(&(host, _)) = self.pages.get((pa >> 12) as usize) {
            if !host.is_null() {
                self.fetch_page = va & !0xfff;
                self.fetch_host = host;
                return Ok(unsafe { (host.add((pa & 0xffc) as usize) as *const u32).read_unaligned() });
            }
        }
        Ok((self.device)(pa, 4, 0, 0))
    }

    fn enter(&mut self, code: u32, at: u32, in_slot: bool, unit: u32) {
        let number = code & 0xff;
        self.exceptions[number as usize & 31] += 1;
        let mut offset = 0x180;
        if number != EXC_INT && code & REFILL == 0 {
            self.last = [at, number, self.cp0[BADVADDR], self.r[31]];
        }
        if self.cp0[STATUS] & 2 == 0 {
            self.cp0[EPC] = if in_slot { at.wrapping_sub(4) } else { at };
            self.cp0[CAUSE] = self.cp0[CAUSE] & 0x7fff_ffff | (in_slot as u32) << 31;
            if code & REFILL != 0 {
                offset = 0;
            }
        }
        if number == EXC_INT && self.cp0[CAUSE] & 1 << 23 != 0 {
            offset = 0x200;
        }
        self.cp0[CAUSE] = self.cp0[CAUSE] & !0x3000_007c | number << 2 | unit << 28;
        self.cp0[STATUS] |= 2;
        self.pc = if self.cp0[STATUS] & 1 << 22 != 0 { 0xbfc0_0200 } else { 0x8000_0000 } + offset;
        self.npc = self.pc + 4;
        self.slot = 0;
        self.fetch_page = NO_PAGE;
    }

    fn read_cp0(&self, reg: usize, sel: u32) -> u32 {
        match (reg, sel) {
            (1, 0) => self.random,
            (COUNT, 0) => self.count(),
            (CAUSE, 0) => self.cp0[CAUSE] | self.lines,
            (15, 0) => 0x0001_8448,
            (16, 0) => 0x8000_0080 | self.cp0[16] & 7,
            // 16 TLB pairs; 16 KB, four ways and 16-byte lines in each cache.
            (16, 1) => 15 << 25 | 2 << 22 | 3 << 19 | 3 << 16 | 2 << 13 | 3 << 10 | 3 << 7,
            (_, 0) => self.cp0[reg],
            _ => 0,
        }
    }

    fn write_cp0(&mut self, reg: usize, sel: u32, v: u32) {
        if sel != 0 {
            return;
        }
        match reg {
            COUNT => {
                self.cp0[COUNT] = v;
                self.count_at = self.cycles;
                self.rearm();
            }
            COMPARE => {
                self.cp0[COMPARE] = v;
                self.cp0[CAUSE] &= !(1 << 15);
                self.rearm();
            }
            STATUS => {
                self.cp0[STATUS] = v & 0xf67f_ff17;
                self.fetch_page = NO_PAGE;
            }
            CAUSE => self.cp0[CAUSE] = self.cp0[CAUSE] & !0x00c0_0300 | v & 0x00c0_0300,
            HI => {
                if (self.cp0[HI] ^ v) & 0xff != 0 {
                    self.flush();
                }
                self.cp0[HI] = v & 0xffff_e0ff;
            }
            CONTEXT => self.cp0[CONTEXT] = v & 0xff80_0000 | self.cp0[CONTEXT] & 0x007f_ffff,
            WIRED => {
                self.cp0[WIRED] = v & 15;
                self.random = TLB_SIZE as u32 - 1;
            }
            1 | BADVADDR | 15 => {}
            _ => self.cp0[reg] = v,
        }
    }

    fn write_tlb(&mut self, i: usize) {
        self.tlb[i % TLB_SIZE] = Entry {
            hi: self.cp0[HI] & !self.cp0[PAGEMASK],
            mask: self.cp0[PAGEMASK] & 0x01ff_e000,
            lo: [self.cp0[LO0] & 0x03ff_ffff, self.cp0[LO1] & 0x03ff_ffff],
        };
        self.flush();
    }

    fn cop0(&mut self, w: u32) -> R<()> {
        if self.user() && self.cp0[STATUS] & 1 << 28 == 0 {
            return Err(EXC_CPU);
        }
        let (rs, rt, rd) = (w >> 21 & 31, (w >> 16 & 31) as usize, (w >> 11 & 31) as usize);
        match rs {
            0 => self.set(rt, self.read_cp0(rd, w & 7)),
            4 => self.write_cp0(rd, w & 7, self.r[rt]),
            16..=31 => match w & 63 {
                1 => {
                    let e = self.tlb[self.cp0[INDEX] as usize % TLB_SIZE];
                    let global = e.lo[0] & e.lo[1] & 1;
                    if (self.cp0[HI] ^ e.hi) & 0xff != 0 {
                        self.flush();
                    }
                    self.cp0[HI] = e.hi;
                    self.cp0[PAGEMASK] = e.mask;
                    self.cp0[LO0] = e.lo[0] & !1 | global;
                    self.cp0[LO1] = e.lo[1] & !1 | global;
                }
                2 => self.write_tlb(self.cp0[INDEX] as usize),
                6 => {
                    self.write_tlb(self.random as usize);
                    self.random = if self.random <= self.cp0[WIRED] { TLB_SIZE as u32 - 1 } else { self.random - 1 };
                }
                8 => {
                    let hi = self.cp0[HI];
                    self.cp0[INDEX] = 0x8000_0000;
                    for (i, e) in self.tlb.iter().enumerate() {
                        if (hi ^ e.hi) & !(e.mask | 0x1fff) == 0
                            && (e.lo[0] & e.lo[1] & 1 != 0 || (hi ^ e.hi) & 0xff == 0)
                        {
                            self.cp0[INDEX] = i as u32;
                        }
                    }
                }
                24 => {
                    let status = self.cp0[STATUS];
                    self.pc = self.cp0[if status & 4 != 0 { ERROREPC } else { EPC }];
                    self.npc = self.pc.wrapping_add(4);
                    self.cp0[STATUS] = status & !(if status & 4 != 0 { 4 } else { 2 });
                    self.ll = false;
                    self.fetch_page = NO_PAGE;
                }
                32 => self.waiting = 1,
                _ => return Err(EXC_RI),
            },
            _ => return Err(EXC_RI),
        }
        Ok(())
    }

    #[inline(always)]
    fn set(&mut self, i: usize, v: u32) {
        self.r[i] = v;
        self.r[0] = 0;
    }

    #[inline(always)]
    fn branch(&mut self, taken: bool, target: u32, likely: bool) {
        // self.pc is already the delay slot's address.
        if taken {
            self.npc = target;
            self.slot = 1;
        } else if likely {
            self.pc = self.npc;
            self.npc = self.pc.wrapping_add(4);
        } else {
            self.slot = 1;
        }
    }

    #[inline(always)]
    fn execute(&mut self, w: u32) -> R<()> {
        let (rs, rt, rd) = ((w >> 21 & 31) as usize, (w >> 16 & 31) as usize, (w >> 11 & 31) as usize);
        let (a, b) = (self.r[rs], self.r[rt]);
        let imm = w as u16 as i16 as i32 as u32;
        let at = a.wrapping_add(imm);
        let near = self.pc.wrapping_add(imm << 2);
        match w >> 26 {
            0 => {
                let sa = w >> 6 & 31;
                let v = match w & 63 {
                    0 => b << sa,
                    1 => return Err(EXC_CPU | 1 << 12), // MOVF, MOVT
                    2 => b >> sa,
                    3 => (b as i32 >> sa) as u32,
                    4 => b << (a & 31),
                    6 => b >> (a & 31),
                    7 => (b as i32 >> (a & 31)) as u32,
                    8 => {
                        self.branch(true, a, false);
                        return Ok(());
                    }
                    9 => {
                        let link = self.pc.wrapping_add(4);
                        self.branch(true, a, false);
                        link
                    }
                    10 if b != 0 => return Ok(()),
                    11 if b == 0 => return Ok(()),
                    10 | 11 => a,
                    12 => return Err(EXC_SYS),
                    13 => return Err(EXC_BP),
                    15 => return Ok(()),
                    16 => self.hi,
                    17 => {
                        self.hi = a;
                        return Ok(());
                    }
                    18 => self.lo,
                    19 => {
                        self.lo = a;
                        return Ok(());
                    }
                    24 => {
                        self.product((a as i32 as i64 * b as i32 as i64) as u64);
                        return Ok(());
                    }
                    25 => {
                        self.product(a as u64 * b as u64);
                        return Ok(());
                    }
                    26 => {
                        if b != 0 {
                            self.lo = (a as i32).wrapping_div(b as i32) as u32;
                            self.hi = (a as i32).wrapping_rem(b as i32) as u32;
                        }
                        return Ok(());
                    }
                    27 => {
                        if b != 0 {
                            self.lo = a / b;
                            self.hi = a % b;
                        }
                        return Ok(());
                    }
                    32 => (a as i32).checked_add(b as i32).ok_or(EXC_OV)? as u32,
                    33 => a.wrapping_add(b),
                    34 => (a as i32).checked_sub(b as i32).ok_or(EXC_OV)? as u32,
                    35 => a.wrapping_sub(b),
                    36 => a & b,
                    37 => a | b,
                    38 => a ^ b,
                    39 => !(a | b),
                    42 => ((a as i32) < b as i32) as u32,
                    43 => (a < b) as u32,
                    48 | 49 | 50 | 51 | 52 | 54 => {
                        return if trap(w & 7, a, b) { Err(EXC_TR) } else { Ok(()) };
                    }
                    _ => return Err(EXC_RI),
                };
                self.set(rd, v);
            }
            1 => match rt {
                0..=3 | 16..=19 => {
                    let taken = (a as i32) < 0;
                    if rt & 16 != 0 {
                        self.set(31, self.pc.wrapping_add(4));
                    }
                    self.branch(taken != (rt & 1 != 0), near, rt & 2 != 0);
                }
                8..=12 | 14 => {
                    if trap(rt as u32 & 7, a, imm) {
                        return Err(EXC_TR);
                    }
                }
                _ => return Err(EXC_RI),
            },
            op @ (2 | 3) => {
                if op == 3 {
                    self.set(31, self.pc.wrapping_add(4));
                }
                self.branch(true, self.pc & 0xf000_0000 | (w & 0x03ff_ffff) << 2, false);
            }
            op @ (4 | 20) => self.branch(a == b, near, op == 20),
            op @ (5 | 21) => self.branch(a != b, near, op == 21),
            op @ (6 | 22) => self.branch(a as i32 <= 0, near, op == 22),
            op @ (7 | 23) => self.branch(a as i32 > 0, near, op == 23),
            8 => {
                let v = (a as i32).checked_add(imm as i32).ok_or(EXC_OV)? as u32;
                self.set(rt, v);
            }
            9 => self.set(rt, at),
            10 => self.set(rt, ((a as i32) < imm as i32) as u32),
            11 => self.set(rt, (a < imm) as u32),
            12 => self.set(rt, a & w & 0xffff),
            13 => self.set(rt, a | w & 0xffff),
            14 => self.set(rt, a ^ w & 0xffff),
            15 => self.set(rt, w << 16),
            16 => return self.cop0(w),
            op @ (17..=19 | 49 | 50 | 53 | 54 | 57 | 58 | 61 | 62) => {
                return Err(EXC_CPU | (op & 3) << 12);
            }
            28 => {
                let old = (self.hi as u64) << 32 | self.lo as u64;
                match w & 63 {
                    0 => self.product(old.wrapping_add((a as i32 as i64 * b as i32 as i64) as u64)),
                    1 => self.product(old.wrapping_add(a as u64 * b as u64)),
                    2 => self.set(rd, a.wrapping_mul(b)),
                    4 => self.product(old.wrapping_sub((a as i32 as i64 * b as i32 as i64) as u64)),
                    5 => self.product(old.wrapping_sub(a as u64 * b as u64)),
                    32 => self.set(rd, a.leading_zeros()),
                    33 => self.set(rd, (!a).leading_zeros()),
                    _ => return Err(EXC_RI),
                }
            }
            32 => {
                let v = self.load(at, 1)?;
                self.set(rt, v as u8 as i8 as i32 as u32);
            }
            33 => {
                let v = self.load(at, 2)?;
                self.set(rt, v as u16 as i16 as i32 as u32);
            }
            34 => {
                // LWL: the bytes up to `at` go to the top of the register.
                let v = self.load(at & !3, 4)?;
                let n = 8 * (3 - (at & 3));
                self.set(rt, v << n | b & !(!0 << n));
            }
            35 => {
                let v = self.load(at, 4)?;
                self.set(rt, v);
            }
            36 => {
                let v = self.load(at, 1)?;
                self.set(rt, v);
            }
            37 => {
                let v = self.load(at, 2)?;
                self.set(rt, v);
            }
            38 => {
                let v = self.load(at & !3, 4)?;
                let n = 8 * (at & 3);
                self.set(rt, v >> n | b & !(!0 >> n));
            }
            40 => self.store(at, 1, b)?,
            41 => self.store(at, 2, b)?,
            42 => {
                // Byte by byte would fault halfway; these stay within one word.
                let n = 8 * (3 - (at & 3));
                self.merge(at, b >> n, !0 >> n)?;
            }
            43 => self.store(at, 4, b)?,
            46 => {
                let n = 8 * (at & 3);
                self.merge(at, b << n, !0 << n)?;
            }
            47 => {
                if self.user() {
                    return Err(EXC_CPU);
                }
            }
            48 => {
                let v = self.load(at, 4)?;
                self.set(rt, v);
                self.ll = true;
            }
            51 => {}
            56 => {
                if self.ll {
                    self.store(at, 4, b)?;
                }
                let done = self.ll as u32;
                self.ll = false;
                self.set(rt, done);
            }
            _ => return Err(EXC_RI),
        }
        Ok(())
    }

    fn merge(&mut self, at: u32, v: u32, mask: u32) -> R<()> {
        self.translate(at, true)?;
        let old = self.load(at & !3, 4)?;
        self.store(at & !3, 4, old & !mask | v & mask)
    }

    fn product(&mut self, v: u64) {
        self.lo = v as u32;
        self.hi = (v >> 32) as u32;
    }

    fn run(&mut self, until: u64) {
        self.stopped = 0;
        while self.cycles < until {
            if self.cycles >= self.timer {
                self.cp0[CAUSE] |= 1 << 15;
                self.rearm();
            }
            let status = self.cp0[STATUS];
            let pending = (self.cp0[CAUSE] | self.lines) & status & 0xff00;
            if pending != 0 {
                self.waiting = 0;
                if status & 7 == 1 {
                    self.enter(EXC_INT, self.pc, self.slot != 0, 0);
                }
            }
            if self.waiting != 0 {
                self.cycles = self.timer.min(until);
                continue;
            }
            let at = self.pc;
            if at == self.stop_pc {
                self.stopped = 1;
                return;
            }
            if at == self.idle_pc {
                self.idled ^= 1;
                if self.idled != 0 {
                    self.waiting = 1;
                    continue;
                }
            }
            let in_slot = self.slot != 0;
            self.slot = 0;
            self.cycles += 1;
            let result = match self.fetch(at) {
                Ok(w) => {
                    self.pc = self.npc;
                    self.npc = self.npc.wrapping_add(4);
                    self.execute(w)
                }
                Err(code) => Err(code),
            };
            if let Err(code) = result {
                self.enter(code & 0xfff, at, in_slot, code >> 12);
            }
        }
    }
}

fn trap(kind: u32, a: u32, b: u32) -> bool {
    match kind {
        0 => a as i32 >= b as i32,
        1 => a >= b,
        2 => (a as i32) < b as i32,
        3 => a < b,
        4 => a == b,
        _ => a != b,
    }
}

/// A processor about to run from `pc`, in kernel mode with interrupts off.
#[no_mangle]
pub extern "C" fn oa_mips_new(device: Device, pc: u32) -> *mut Mips {
    let mut m = Box::new(Mips {
        r: [0; 32],
        hi: 0,
        lo: 0,
        pc,
        npc: pc.wrapping_add(4),
        cp0: [0; 32],
        lines: 0,
        waiting: 0,
        slot: 0,
        ratio: 2,
        cycles: 0,
        count_at: 0,
        stop_pc: 1,
        stopped: 0,
        exceptions: [0; 32],
        last: [0; 4],
        idle_pc: 1,
        idled: 0,
        tlb: [Entry::default(); TLB_SIZE],
        soft: vec![Soft { read: NO_PAGE, write: NO_PAGE, phys: 0 }; SOFT],
        pages: vec![(std::ptr::null_mut(), false); PAGES],
        device,
        fetch_page: NO_PAGE,
        fetch_host: std::ptr::null_mut(),
        random: TLB_SIZE as u32 - 1,
        timer: 1 << 32,
        ll: false,
    });
    m.cp0[STATUS] = 0;
    // Distinct pages, so that no address matches before the TLB is written.
    for (i, e) in m.tlb.iter_mut().enumerate() {
        e.hi = 0x8000_0000 + ((i as u32) << 13);
    }
    m.cp0[16] = 3;
    m.rearm();
    Box::into_raw(m)
}

/// # Safety
/// `m` comes from oa_mips_new and is not used afterwards.
#[no_mangle]
pub unsafe extern "C" fn oa_mips_free(m: *mut Mips) {
    drop(Box::from_raw(m));
}

/// Map `size` bytes at `host`, both whole 4-KB pages, to a physical address.
///
/// # Safety
/// `host` must stay valid while `m` runs.
#[no_mangle]
pub unsafe extern "C" fn oa_mips_map(m: *mut Mips, phys: u32, host: *mut u8, size: u32, writable: u32) {
    let m = &mut *m;
    for i in 0..size >> 12 {
        let page = if host.is_null() { host } else { host.add((i as usize) << 12) };
        m.pages[((phys >> 12) + i) as usize] = (page, writable != 0);
    }
    m.fetch_page = NO_PAGE;
}

/// Run until `cycles` reaches `until`, or `stop_pc`. Returns the new cycle count.
///
/// # Safety
/// `m` comes from oa_mips_new. The device callback may change the shared fields.
#[no_mangle]
pub unsafe extern "C" fn oa_mips_run(m: *mut Mips, until: u64) -> u64 {
    (*m).run(until);
    (*m).cycles
}
