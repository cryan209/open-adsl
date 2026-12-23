//! The AR7 bench's C62x core, a port of tools/ar7/reset.py.
//!
//! Python stays the authority. This code runs only packets it reproduces
//! exactly, and stops *before* any other: register-space reads, unknown
//! operands that Python refuses, unsupported opcodes, conflicts and faults.
//! The caller then executes that packet, or raises its error, in Python.
//! Decode branches keep reset.py's order, because their masks overlap.

use std::mem::MaybeUninit;
use std::slice;

const MASK: i64 = 0xffff_ffff;
const UNKNOWN: i64 = -1; // Python's None, in every slot below.
const RAM: u32 = 0x8000_0000;
const RAM_SIZE: usize = 0x20000;

// Slots of the shared i64 state. tools/ar7/native.py uses the same layout.
const PC: usize = 0;
const CYCLES: usize = 1;
const AMR: usize = 2;
const ICR: usize = 3;
const CSR: usize = 4;
const IER: usize = 5;
const ISR: usize = 6;
const IRP: usize = 7;
const NRP: usize = 8;
const RETURN_PENDING: usize = 9;
const RETURNS: usize = 10;
const ACTIVE_IRQ: usize = 11;
const BRANCHES: usize = 12;
const LOADS: usize = 25;
const SATS: usize = 218;
// reset.py's STARTUP_MMIO and CL_DMA_MMIO outside the ranges below.
const LOGGED: [u32; 17] = [
    0x0200_0600, 0x0200_07a0, 0x0200_07a4, 0x0200_0300, 0x0200_0304, 0x0200_0500, 0x0200_0504, 0x0200_0508,
    0x0200_0540, 0x0200_0544, 0x0200_0548, 0x0200_0200, 0x0200_0204, 0x0200_0208, 0x0200_0580, 0x0200_0584, 0x0200_0588,
];
const REGS: usize = 283;
const SLOTS: usize = 315;
const MAX_BRANCH: usize = 6;
const MAX_LOAD: usize = 64;
const MAX_SAT: usize = 64;

#[repr(C)]
pub struct Config {
    image: *const u8, // Resident bytes at 0..0x20000, then at 0x80000000.
    image_tag: *const u8,
    ram: *mut u8,
    ram_tag: *mut u8, // 0 never written, 1 known, 2 written with an unknown value.
    payload: *const u8,
    payload_len: u64,
    overlay_base: u64,
    overlay_window: u64, // 0 without an overlay.
    stop_pc: u64, // Stop on entering stop_pc..stop_end.
    stop_end: u64,
    bail_pc: u64,
    watch: [u64; 6],
    mmio_writes: u64,
    config_reads: u64, // reset.py's probe_308c is set.
    pause_after: u64,  // From this cycle, stop where an interrupt could enter.
}

#[derive(Clone, Copy, Default)]
struct Lane {
    writes: [(u8, i64); 2],
    count: usize,
    control: Option<(usize, i64)>,
    store: Option<(u32, u32, i64)>,
    mmio: Option<(u32, i64)>,
    load: Option<(i64, u8, i64)>,
    sat: Option<i64>,
    branch: Option<i64>,
    irq_return: bool,
    cycles: i64,
    event: Option<(i64, i64, i64)>,
}

impl Lane {
    fn set(&mut self, reg: usize, value: i64) {
        for w in &mut self.writes[..self.count] {
            if w.0 as usize == reg {
                w.1 = value;
                return;
            }
        }
        self.writes[self.count] = (reg as u8, value);
        self.count += 1;
    }
}

struct Core<'a> {
    c: &'a Config,
    s: &'a mut [i64],
    image: &'a [u8],
    image_tag: &'a [u8],
    ram: &'a mut [u8],
    ram_tag: &'a mut [u8],
    payload: &'a [u8],
}

#[inline(always)]
fn sx(value: i64, bits: u32) -> i64 {
    (value << (64 - bits)) >> (64 - bits)
}

#[inline(always)]
fn bits(value: i64) -> i64 {
    64 - value.leading_zeros() as i64
}

impl Core<'_> {
    #[inline(always)]
    fn overlay(&self, addr: u32, size: usize) -> Option<Option<&[u8]>> {
        let (base, a) = (self.c.overlay_base, addr as u64);
        if self.c.overlay_window == 0 || a >= base + self.c.overlay_window || a + size as u64 <= base {
            return Some(None);
        }
        let first = a.checked_sub(base)? as usize;
        self.payload.get(first..first + size).map(Some)
    }

    #[inline(always)]
    fn fetch(&self, addr: u32) -> Option<u32> {
        if addr as usize + 4 > RAM_SIZE {
            return None;
        }
        let b = match self.overlay(addr, 4)? {
            Some(b) => b,
            None => {
                let a = addr as usize;
                if self.image_tag[a..a + 4] != [1; 4] {
                    return None;
                }
                &self.image[a..a + 4]
            }
        };
        Some(u32::from_le_bytes([b[0], b[1], b[2], b[3]]))
    }

    /// A data byte: outer None stops the core, UNKNOWN is Python's None.
    #[inline(always)]
    fn byte(&self, addr: u32) -> Option<i64> {
        if let Some(b) = self.overlay(addr, 1)? {
            return Some(b[0] as i64);
        }
        let mut at = addr as usize;
        if addr >= RAM {
            at = (addr - RAM) as usize;
            if at >= RAM_SIZE {
                return None;
            }
            match self.ram_tag[at] {
                1 => return Some(self.ram[at] as i64),
                2 => return Some(UNKNOWN),
                _ => at += RAM_SIZE,
            }
        } else if at >= RAM_SIZE {
            return None;
        }
        (self.image_tag[at] == 1).then(|| self.image[at] as i64)
    }

    #[inline(always)]
    fn data(&self, bank: usize, index: usize) -> Option<i64> {
        (index < 16).then(|| self.s[REGS + 16 * bank + index])
    }

    #[inline(always)]
    fn read(&self, bank: usize, index: usize) -> Option<i64> {
        self.data(bank, index).filter(|&v| v != UNKNOWN)
    }

    fn adjust(&self, bank: usize, index: usize, base: i64, delta: i64) -> Option<i64> {
        let amr = self.s[AMR];
        let mode = if (4..=7).contains(&index) { (amr >> (bank * 8 + 2 * (index - 4))) & 3 } else { 0 };
        let adjusted = base.wrapping_add(delta) & MASK;
        match mode {
            0 => Some(adjusted),
            3 => None,
            _ => {
                let exponent = (amr >> (if mode == 1 { 16 } else { 21 })) & 31;
                let mask = (1i64 << (exponent + 1)) - 1;
                Some((base & !mask) | (adjusted & mask))
            }
        }
    }

    /// Evaluate one instruction against the state before its packet.
    #[inline(always)]
    fn eval(&self, pc: u32, mut w: u32, single: bool) -> Option<Lane> {
        let mut l = Lane { cycles: 1, ..Lane::default() };
        let predicate = (w >> 29) & 7;
        if predicate > 5 || (predicate == 0 && w & (1 << 28) != 0) {
            return None;
        }
        if predicate != 0 {
            let (bank, reg) = [(1, 0), (1, 1), (1, 2), (0, 1), (0, 2)][predicate as usize - 1];
            if (self.read(bank, reg)? != 0) == (w & (1 << 28) != 0) {
                return Some(l);
            }
            w &= 0x0fff_ffff;
        }
        let side = ((w >> 1) & 1) as usize;
        let dst = ((w >> 23) & 31) as usize;
        let mut src2 = ((w >> 18) & 31) as usize;
        let mut src1 = ((w >> 13) & 31) as usize;
        let cross = side ^ ((w >> 12) & 1) as usize;
        let im5 = sx(src1 as i64, 5);
        let op = w & 0xffc;
        let (op7, dop) = (w & 0x7c, (w >> 7) & 63);
        let now = self.s[CYCLES];
        let mut long = false;
        // UNKNOWN operands spread to the result, as reset.py's unknown_result.
        macro_rules! known {
            ([$($v:ident),*], $e:expr) => {
                if $($v == UNKNOWN)||* { None } else { Some($e as i128) }
            };
        }
        macro_rules! saturate {
            ($e:expr) => {{
                let v: i64 = $e;
                let clamped = v.clamp(-0x8000_0000, 0x7fff_ffff);
                if clamped != v {
                    l.sat = Some(now + 2);
                }
                clamped
            }};
        }
        let result: Option<i128> = if w & 0x3c == 0x28 {
            let imm = ((w >> 7) & 0xffff) as i64;
            Some(if w & 0x40 != 0 { (self.read(side, dst)? & 0xffff) | (imm << 16) } else { sx(imm, 16) } as i128)
        } else if w == 0x0018_00e2 {
            if !single || self.s[IRP] == UNKNOWN || self.s[BRANCHES] != 0 {
                return None;
            }
            l.branch = Some(self.s[IRP]);
            l.irq_return = true;
            return Some(l);
        } else if op7 == 0x50 {
            Some((self.read(side, dst)? + sx(((w >> 7) & 0xffff) as i64, 16)) as i128)
        } else if w & 0x0f83_effe == 0x362 {
            l.branch = Some(self.read(cross, src2)?);
            return Some(l);
        } else if op7 == 0x10 {
            l.branch = Some(((pc & !31) as i64 + 4 * sx(((w >> 7) & 0x1f_ffff) as i64, 21)) & MASK);
            return Some(l);
        } else if w & 0xfffe_1ffe == 0 && (w >> 13) <= 8 {
            l.cycles = (w >> 13) as i64 + 1;
            if single {
                for i in 0..self.s[BRANCHES] as usize {
                    l.cycles = l.cycles.min(self.s[BRANCHES + 2 + 2 * i]);
                }
            }
            return Some(l);
        } else if op7 == 0x40 && (0x10..=0x13).contains(&dop) {
            if src2 == src1 && dop == 0x11 {
                Some(0)
            } else {
                let y = if dop & 2 != 0 { src1 as i64 } else { self.data(side, src1)? };
                let x = self.data(side, src2)?;
                known!([x, y], if dop & 1 != 0 { x - y } else { x + y })
            }
        } else if op == 0x578 || op == 0x5f8 {
            let (x, y) = (self.data(side, src1)?, self.data(cross, src2)?);
            long = true;
            known!([x, y], if w & 0x80 != 0 { x - y } else { x + y })
        } else if matches!(op, 0x418 | 0x438 | 0x538) {
            if src2 % 2 != 0 || src2 >= 15 {
                return None;
            }
            let (lo, hi) = (self.data(side, src2)?, self.data(side, src2 + 1)?);
            let x = if op == 0x418 { im5 & MASK } else { self.data(cross, src1)? };
            long = true;
            known!([lo, hi, x], ((hi & 255) << 32 | lo) + if w & 0x100 != 0 { x } else { sx(x, 32) })
        } else if matches!(op, 0x78 | 0xf8 | 0x2f8 | 0x1e0 | 0x5e0 | 0x478 | 0x4f8 | 0x6f8) {
            let (lb, rb) = if matches!(op, 0x2f8 | 0x6f8) { (cross, side) } else { (side, cross) };
            let (x, y) = (self.data(lb, src1)?, self.data(rb, src2)?);
            long = matches!(op, 0x478 | 0x4f8 | 0x6f8);
            let add = matches!(op, 0x78 | 0x1e0 | 0x478);
            if !add && (lb, src1) == (rb, src2) {
                Some(0)
            } else {
                known!([x, y], if add { sx(x, 32) + sx(y, 32) } else { sx(x, 32) - sx(y, 32) })
            }
        } else if op == 0x5a0 || op == 0xd8 {
            let y = self.data(cross, src2)?;
            known!([y], im5 - y)
        } else if op == 0x978 {
            let (x, y) = (self.read(side, src1)?, self.read(cross, src2)?);
            Some(if x >= y { ((x - y) << 1) | 1 } else { x << 1 } as i128)
        } else if matches!(op, 0x278 | 0x1d8 | 0x1f8 | 0x3f8) {
            let (lb, rb) = if op == 0x3f8 { (cross, side) } else { (side, cross) };
            let x = if op == 0x1d8 { im5 & MASK } else { self.data(lb, src1)? };
            let y = self.data(rb, src2)?;
            if x == UNKNOWN || y == UNKNOWN {
                None
            } else {
                let (x, y) = (sx(x, 32), sx(y, 32));
                Some(saturate!(if op == 0x278 { x + y } else { x - y }) as i128)
            }
        } else if op == 0x358 {
            let y = self.data(cross, src2)?;
            if y == 0x8000_0000 {
                return None;
            }
            known!([y], sx(y, 32).abs())
        } else if op == 0x8f8 || op == 0xaf8 {
            let (x, y) = (self.data(side, src1)?, self.data(cross, src2)?);
            known!([x, y], if op == 0x8f8 { sx(x, 32) > sx(y, 32) } else { sx(x, 32) < sx(y, 32) })
        } else if op == 0xa78 {
            Some((self.read(side, src1)? == self.read(cross, src2)?) as i128)
        } else if op == 0x9d8 || op == 0x9f8 {
            let x = if op == 0x9d8 { src1 as i64 } else { self.read(side, src1)? };
            Some((x > self.read(cross, src2)?) as i128)
        } else if op == 0xbd8 || op == 0xbf8 {
            let x = if op == 0xbd8 { src1 as i64 } else { self.read(side, src1)? };
            Some((x < self.read(cross, src2)?) as i128)
        } else if matches!(op, 0xad8 | 0xa58 | 0x8d8) {
            let y = sx(self.read(cross, src2)?, 32);
            Some(match op {
                0xa58 => im5 == y,
                0xad8 => im5 < y,
                _ => im5 > y,
            } as i128)
        } else if op == 0x58 {
            let y = self.data(cross, src2)?;
            known!([y], y + im5)
        } else if op == 0xf58 || op == 0xf78 {
            let y = self.read(cross, src2)?;
            Some((y & if op == 0xf78 { self.read(side, src1)? } else { im5 }) as i128)
        } else if op7 == 0x40 && matches!(dop, 0x30 | 0x32 | 0x34 | 0x36 | 0x38 | 0x3a) {
            let idx = if dop & 2 != 0 { src1 as i64 } else { self.data(side, src1)? };
            let base = self.data(side, src2)?;
            if idx == UNKNOWN || base == UNKNOWN {
                None
            } else {
                Some(self.adjust(side, src2, base, idx << ((dop - 0x30) >> 2))? as i128)
            }
        } else if op7 == 0x40 && matches!(dop, 0x31 | 0x33) {
            let mode_free = !(4..=7).contains(&src2)
                || (self.s[AMR] >> (side * 8 + 2 * (src2 - 4))) & 3 == 0;
            Some(if dop == 0x33 {
                self.adjust(side, src2, self.read(side, src2)?, -(src1 as i64))?
            } else if src1 == src2 && mode_free {
                0
            } else {
                self.adjust(side, src2, self.read(side, src2)?, -self.read(side, src1)?)?
            } as i128)
        } else if op7 == 0x40 && matches!(dop, 0x35 | 0x37 | 0x39 | 0x3b) {
            let idx = if dop & 2 != 0 { src1 as i64 } else { self.read(side, src1)? };
            let scale = if dop < 0x39 { 2 } else { 4 };
            Some(self.adjust(side, src2, self.read(side, src2)?, -scale * idx)? as i128)
        } else if op == 0x1a0 {
            let y = self.data(cross, src2)?;
            known!([y], y + im5)
        } else if matches!(op, 0x80 | 0x100 | 0x180 | 0x280 | 0x380 | 0x480 | 0x500 | 0x580 | 0x780
                             | 0x880 | 0x900 | 0xa80 | 0xc80 | 0xd00 | 0xd80 | 0xe80 | 0xf00) {
            if dst >= 16 {
                return None;
            }
            let x = if op == 0xf00 { im5 } else { self.data(side, src1)? };
            let y = self.data(cross, src2)?;
            let mut product = UNKNOWN;
            if (op == 0xf00 || x != UNKNOWN) && y != UNKNOWN {
                let ux = matches!(op, 0x180 | 0x380 | 0x280 | 0x780 | 0x80 | 0x480 | 0x100 | 0x500 | 0x580);
                let uy = matches!(op, 0x180 | 0x380 | 0x280 | 0x80 | 0x100 | 0x880 | 0x900 | 0xa80);
                let mut x = (x >> if ux { 16 } else { 0 }) & 0xffff;
                let mut y = (y >> if uy { 16 } else { 0 }) & 0xffff;
                if (ux && !matches!(op, 0x380 | 0x280 | 0x780))
                    || matches!(op, 0xc80 | 0x880 | 0x900 | 0xd00 | 0xd80 | 0xf00) {
                    x = sx(x, 16);
                }
                if !matches!(op, 0x180 | 0x380 | 0x780 | 0x580 | 0xd80 | 0xf00) {
                    y = sx(y, 16);
                }
                product = x * y * if matches!(op, 0x100 | 0x500 | 0x900 | 0xd00) { 2 } else { 1 };
                if product == 0x8000_0000 {
                    product = 0x7fff_ffff;
                    l.sat = Some(now + 3);
                }
                product &= MASK;
            }
            l.load = Some((now + 2, (16 * side + dst) as u8, product));
            return Some(l);
        } else if w & 0x3fffc == 0x818 {
            if w & 0x1000 != 0 || src2 % 2 != 0 || src2 >= 15 {
                return None;
            }
            let (lo, hi) = (self.read(side, src2)?, self.read(side, src2 + 1)?);
            Some(saturate!(sx(((hi & 255) << 32) | lo, 40)) as i128)
        } else if op == 0x4a0 {
            let y = self.data(cross, src2)?;
            long = true;
            known!([y], sx(y, 32) << src1)
        } else if matches!(op, 0x920 | 0xc20 | 0xd20 | 0xc60 | 0xd60) {
            if w & 0x1000 != 0 || src2 % 2 != 0 || src2 >= 15 {
                return None;
            }
            let (lo, hi) = (self.data(side, src2)?, self.data(side, src2 + 1)?);
            long = true;
            if lo == UNKNOWN || hi == UNKNOWN {
                None
            } else {
                let mut v = ((hi & 255) << 32) | lo;
                if matches!(op, 0xd20 | 0xd60) {
                    v = sx(v, 40);
                }
                let shift = if w & 0x40 != 0 { self.read(side, src1)? & 63 } else { src1 as i64 };
                Some(if matches!(op, 0xc20 | 0xc60) { (v as i128) << shift } else { (v >> shift) as i128 })
            }
        } else if matches!(op, 0xc00 | 0xb80 | 0xf80) {
            if dst >= 16 {
                return None;
            }
            let product = if op == 0xc00 && src1 == 0 {
                0
            } else {
                let y = self.read(cross, src2)?;
                match op {
                    0xc00 => im5 * sx(y & 0xffff, 16),
                    0xb80 => (self.read(side, src1)? & 0xffff) * (y >> 16),
                    _ => (self.read(side, src1)? & 0xffff) * (y & 0xffff),
                }
            };
            l.load = Some((now + 2, (16 * side + dst) as u8, product & MASK));
            return Some(l);
        } else if w & 0x3effc == 0xc78 {
            let y = self.read(cross, src2)?;
            Some((31 - bits(y ^ if y >> 31 != 0 { MASK } else { 0 })) as i128)
        } else if op == 0xd58 {
            if src1 > 1 {
                return None;
            }
            let y = self.read(cross, src2)?;
            Some((32 - bits(if src1 != 0 { y } else { y ^ MASK })) as i128)
        } else if op == 0x460 {
            let (x, y) = (self.data(side, src1)?, self.data(cross, src2)?);
            known!([x, y], ((x - y) & 0xffff) | (((x >> 16) - (y >> 16)) << 16))
        } else if op == 0xae0 || op == 0xbe0 {
            let control = self.read(side, src1)?;
            let shifted = (self.read(cross, src2)? << ((control >> 5) & 31)) & MASK;
            Some((if w & 0x100 != 0 { sx(shifted, 32) } else { shifted } >> (control & 31)) as i128)
        } else if matches!(w & 0xfc, 0x08 | 0x48) {
            let shifted = (self.read(side, src2)? << src1) & MASK;
            Some((if w & 0xfc == 0x08 { shifted } else { sx(shifted, 32) } >> ((w >> 8) & 31)) as i128)
        } else if op == 0x8a0 || op == 0x8e0 {
            let shift = if op == 0x8e0 { self.read(side, src1)? & 31 } else { src1 as i64 };
            Some(saturate!(sx(self.read(cross, src2)?, 32) << shift) as i128)
        } else if op == 0x9a0 || op == 0x9e0 {
            let shift = if op == 0x9e0 { self.read(side, src1)? & 63 } else { src1 as i64 };
            Some((self.read(cross, src2)? >> shift) as i128)
        } else if matches!(op, 0xda0 | 0xde0 | 0xca0 | 0xce0) {
            let shift = if op & 0x40 != 0 { self.read(side, src1)? & 63 } else { src1 as i64 };
            let y = self.data(cross, src2)?;
            known!([y], if op & 0x100 != 0 { (sx(y, 32) >> shift) as i128 } else { (y as i128) << shift })
        } else if op == 0xdd8 || op == 0xdf8 {
            let x = if op == 0xdd8 { im5 } else { self.read(side, src1)? };
            Some((x ^ self.read(cross, src2)?) as i128)
        } else if matches!(op, 0x6a0 | 0x6e0 | 0xfd8 | 0xff8) {
            let x = if matches!(op, 0x6a0 | 0xfd8) { im5 } else { self.read(side, src1)? };
            Some((x | self.read(cross, src2)?) as i128)
        } else if matches!(w & 0xfc, 0x88 | 0xc8) {
            let (low, high) = (src1, ((w >> 8) & 31) as usize);
            if high < low {
                return None;
            }
            let mask = ((1i64 << (high - low + 1)) - 1) << low;
            let y = self.read(side, src2)?;
            Some(if w & 0xfc == 0xc8 { y & !mask } else { y | mask } as i128)
        } else if op == 0xee0 || op == 0xfe0 {
            let control = self.read(side, src1)?;
            let (low, high) = ((control >> 5) & 31, control & 31);
            if high < low {
                return None;
            }
            let mask = ((1i64 << (high - low + 1)) - 1) << low;
            let y = self.read(cross, src2)?;
            Some(if op == 0xfe0 { y & !mask } else { y | mask } as i128)
        } else if matches!(op, 0x7a0 | 0x7e0 | 0x2a0 | 0x2e0) {
            let y = self.read(cross, src2)?;
            let x = if op & 0x40 != 0 { self.read(side, src1)? } else { im5 };
            Some(if op & 0x400 != 0 { y & x } else { y ^ x } as i128)
        } else if matches!(w & 0x003f_fffe, 0x0004_03e2 | 0x0018_03e2 | 0x001c_03e2) {
            let v = self.s[match w & 0x003f_fffe {
                0x0004_03e2 => CSR,
                0x0018_03e2 => IRP,
                _ => NRP,
            }];
            if v == UNKNOWN {
                return None;
            }
            Some(v as i128)
        } else if w & 0x0003_effe == 0x3a2 && matches!(dst, 0 | 1 | 2 | 3 | 4 | 6 | 7) {
            let field = [AMR, CSR, ISR, ICR, IER, 0, IRP, NRP][dst];
            let mut v = self.read(1 ^ ((w >> 12) & 1) as usize, src2)?;
            if field == CSR {
                v = (v & 3) | (self.s[CSR] & v & 0x200);
            }
            l.control = Some((field, v));
            return Some(l);
        } else if matches!(w & 0x17c, 0x04 | 0x14 | 0x24 | 0x34 | 0x44 | 0x64 | 0x54 | 0x74) || w & 0xc == 0xc {
            let far = w & 0xc == 0xc;
            let kind = if far { op7 & !8 } else { w & 0x17c };
            let size = match kind {
                0x14 | 0x24 | 0x34 => 1,
                0x04 | 0x44 | 0x54 => 2,
                _ => 4,
            };
            let mut bank = ((w >> 7) & 1) as usize;
            let mut mode = (w >> 9) & 15;
            if far {
                bank = 1;
                mode = 1;
                src2 = if w & 0x80 != 0 { 15 } else { 14 };
                src1 = ((w >> 8) & 0x7fff) as usize;
            }
            let base = self.read(bank, src2)?;
            if dst >= 16 || matches!(mode, 2 | 3 | 6 | 7) {
                return None;
            }
            let offset = if mode & 4 != 0 { self.read(bank, src1)? } else { src1 as i64 };
            let step = size as i64 * offset;
            let adjusted = self.adjust(bank, src2, base, if mode & 1 != 0 { step } else { -step })?;
            let mut addr = if matches!(mode, 10 | 11 | 14 | 15) { base } else { adjusted } as u32;
            if matches!(pc, 0xc14 | 0xc30) && kind == 0x04 && self.c.config_reads != 0 {
                addr &= !1;
            }
            if addr % size != 0 {
                return None;
            }
            let value;
            if matches!(kind, 0x34 | 0x54 | 0x74) {
                let raw = self.s[REGS + 16 * side + dst];
                value = if raw == UNKNOWN { raw } else { raw & ((1i64 << (size * 8)) - 1) };
                if (RAM..=RAM + RAM_SIZE as u32 - size).contains(&addr) {
                    l.store = Some((addr, size, value));
                } else if value != UNKNOWN && self.c.mmio_writes != 0
                    && ((0x0204_0000..0x0204_0180).contains(&addr)
                        || size == 4 && ((0x0201_0000..0x0203_2000).contains(&addr)
                                         || (0x0209_0000..0x0209_1000).contains(&addr)
                                         || LOGGED.contains(&addr))) {
                    l.mmio = Some((addr, value));
                } else {
                    return None;
                }
            } else {
                if !matches!(addr >> 24, 0 | 0x80) {
                    return None;
                }
                let (mut v, mut unknown) = (0i64, false);
                for i in 0..size {
                    let b = self.byte(addr + i)?;
                    unknown |= b == UNKNOWN;
                    v |= (b & 255) << (8 * i);
                }
                if matches!(kind, 0x24 | 0x44) {
                    v = sx(v, size * 8) & MASK;
                }
                value = if unknown { UNKNOWN } else { v };
                l.load = Some((now + 5, (16 * side + dst) as u8, value));
            }
            if mode >= 8 {
                l.set(16 * bank + src2, adjusted);
            }
            l.event = Some((kind as i64, addr as i64, value));
            return Some(l);
        } else {
            return None;
        };
        if dst >= 16 || (long && dst % 2 != 0) {
            return None;
        }
        let reg = 16 * side + dst;
        if long {
            l.set(reg + 1, result.map_or(UNKNOWN, |v| ((v >> 32) & 255) as i64));
        }
        l.set(reg, result.map_or(UNKNOWN, |v| v as i64 & MASK));
        Some(l)
    }
}

/// Run up to `budget` execute packets. Returns packets << 8 | reason:
/// 0 budget, 1 interrupt return, 2 at a stop address, 3 Python must take the next
/// packet, 4 a log is full, 5 interruptible at or after pause_after. `counts` holds the MMIO and event log lengths.
///
/// # Safety
/// All pointers must cover the sizes laid out in tools/ar7/native.py.
#[no_mangle]
pub unsafe extern "C" fn oa_c62x_run(config: *const Config, state: *mut i64, budget: u64,
                                     mmio: *mut i64, events: *mut i64, log_size: usize,
                                     counts: *mut u64) -> u64 {
    let c = &*config;
    let mmio = slice::from_raw_parts_mut(mmio, 3 * log_size);
    let events = slice::from_raw_parts_mut(events, 5 * log_size);
    let counts = slice::from_raw_parts_mut(counts, 2);
    let mut core = Core {
        c,
        s: slice::from_raw_parts_mut(state, SLOTS),
        image: slice::from_raw_parts(c.image, 2 * RAM_SIZE),
        image_tag: slice::from_raw_parts(c.image_tag, 2 * RAM_SIZE),
        ram: slice::from_raw_parts_mut(c.ram, RAM_SIZE),
        ram_tag: slice::from_raw_parts_mut(c.ram_tag, RAM_SIZE),
        payload: if c.payload_len == 0 { &[] } else { slice::from_raw_parts(c.payload, c.payload_len as usize) },
    };
    let (mut wrote, mut seen) = (0usize, 0usize);
    let mut done = 0u64;
    let reason = loop {
        if done >= budget {
            break 0;
        }
        let pc = core.s[PC] as u32;
        if done != 0 && (c.stop_pc..c.stop_end).contains(&(pc as u64)) {
            break 2;
        }
        if core.s[CYCLES] as u64 >= c.pause_after && core.s[BRANCHES] == 0
            && core.s[LOADS] == 0 && core.s[CSR] & 1 != 0 {
            break 5;
        }
        if pc as u64 == c.bail_pc {
            break 3;
        }
        if wrote + 8 > log_size || seen + 8 > log_size {
            break 4;
        }
        match packet(&mut core, pc, mmio, &mut wrote, events, &mut seen) {
            None => break 3,
            Some(returned) => {
                done += 1;
                if returned {
                    break 1;
                }
            }
        }
    };
    counts[0] = wrote as u64;
    counts[1] = seen as u64;
    done << 8 | reason
}

/// One execute packet, or None with nothing changed.
fn packet(core: &mut Core, pc: u32, mmio: &mut [i64], wrote: &mut usize,
          events: &mut [i64], seen: &mut usize) -> Option<bool> {
    let mut lanes = [const { MaybeUninit::<(u32, u32, Lane)>::uninit() }; 8];
    let mut n = 0;
    let mut point = pc;
    loop {
        if n != 0 && point & !31 != pc & !31 {
            return None;
        }
        if point as u64 == core.c.bail_pc {
            return None;
        }
        let w = core.fetch(point)?;
        lanes[n].write((point, w, core.eval(point, w & !1, n == 0 && w & 1 == 0)?));
        n += 1;
        point = point.wrapping_add(4);
        if w & 1 == 0 {
            break;
        }
    }
    // The loop above wrote exactly the first n entries, and Lane has no drop.
    let lanes = unsafe { &*(&lanes[..n] as *const [MaybeUninit<(u32, u32, Lane)>] as *const [(u32, u32, Lane)]) };

    // Check everything that could stop the packet before changing any state.
    let (mut reg_mask, mut control_mask, mut cycles) = (0u32, 0u32, 1);
    let (mut branch, mut loads, mut sats) = (None, 0, 0);
    let mut stores = [(0u32, 0u32); 8];
    let mut stored = 0;
    for (_, _, l) in lanes.iter() {
        for &(reg, v) in &l.writes[..l.count] {
            if core.s[REGS + reg as usize] != v {
                if reg_mask & (1 << reg) != 0 {
                    return None;
                }
                reg_mask |= 1 << reg;
            }
        }
        if let Some((field, v)) = l.control {
            if core.s[field] != v {
                if control_mask & (1 << field) != 0 {
                    return None;
                }
                control_mask |= 1 << field;
            }
        }
        if let Some((addr, size, _)) = l.store {
            if stores[..stored].iter().any(|&(a, s)| addr < a + s && a < addr + size) {
                return None; // Python decides whether overlapping stores agree.
            }
            stores[stored] = (addr, size);
            stored += 1;
        }
        if l.branch.is_some() {
            if branch.is_some() {
                return None;
            }
            branch = l.branch;
        }
        loads += l.load.is_some() as usize;
        sats += l.sat.is_some() as usize;
        cycles = cycles.max(l.cycles);
    }
    let pending = core.s[BRANCHES] as usize;
    let mut due = None;
    for i in 0..pending {
        let (dest, remaining) = (core.s[BRANCHES + 1 + 2 * i], core.s[BRANCHES + 2 + 2 * i]);
        if remaining <= cycles {
            if due.is_some() || remaining != cycles {
                return None;
            }
            due = Some(dest);
        }
    }
    if pending + 1 > MAX_BRANCH || core.s[LOADS] as usize + loads > MAX_LOAD
        || core.s[SATS] as usize + sats > MAX_SAT {
        return None;
    }

    // Commit.
    let before: [i64; 32] = core.s[REGS..REGS + 32].try_into().unwrap();
    let old: [i64; 12] = core.s[..12].try_into().unwrap();
    for (at, word, l) in lanes.iter() {
        for &(reg, v) in &l.writes[..l.count] {
            if before[reg as usize] != v {
                core.s[REGS + reg as usize] = v;
            }
        }
        if let Some((field, v)) = l.control {
            if old[field] != v {
                core.s[field] = v;
            }
        }
        if let Some((addr, size, v)) = l.store {
            for i in 0..size as usize {
                let a = (addr - RAM) as usize + i;
                if v == UNKNOWN {
                    core.ram_tag[a] = 2;
                } else {
                    core.ram_tag[a] = 1;
                    core.ram[a] = (v >> (8 * i)) as u8;
                }
            }
        }
        if let Some((addr, v)) = l.mmio {
            mmio[3 * *wrote..3 * *wrote + 3].copy_from_slice(&[*at as i64, addr as i64, v]);
            *wrote += 1;
        }
        if let Some((ready, reg, v)) = l.load {
            let i = core.s[LOADS] as usize;
            core.s[LOADS + 1 + 3 * i..LOADS + 4 + 3 * i].copy_from_slice(&[ready, reg as i64, v]);
            core.s[LOADS] += 1;
        }
        if let Some(ready) = l.sat {
            let i = core.s[SATS] as usize;
            core.s[SATS + 1 + i] = ready;
            core.s[SATS] += 1;
        }
        if let Some((kind, addr, v)) = l.event {
            if core.c.watch.contains(&(*at as u64)) {
                events[5 * *seen..5 * *seen + 5].copy_from_slice(&[*at as i64, *word as i64, kind, addr, v]);
                *seen += 1;
            }
        }
        if l.irq_return {
            core.s[RETURN_PENDING] = 1;
        }
    }

    // reset.py's advance().
    let mut kept = 0;
    for i in 0..pending {
        let (dest, remaining) = (core.s[BRANCHES + 1 + 2 * i], core.s[BRANCHES + 2 + 2 * i]);
        if remaining > cycles {
            core.s[BRANCHES + 1 + 2 * kept] = dest;
            core.s[BRANCHES + 2 + 2 * kept] = remaining - cycles;
            kept += 1;
        }
    }
    let mut returned = false;
    let mut next = point as i64;
    if let Some(dest) = due {
        next = dest;
        if core.s[RETURN_PENDING] != 0 {
            core.s[CSR] = (core.s[CSR] & !1) | ((core.s[CSR] >> 1) & 1);
            core.s[IRP] = UNKNOWN;
            core.s[ACTIVE_IRQ] = UNKNOWN;
            core.s[RETURN_PENDING] = 0;
            core.s[RETURNS] += 1;
            returned = true;
        }
    }
    if let Some(target) = branch {
        core.s[BRANCHES + 1 + 2 * kept] = target;
        core.s[BRANCHES + 2 + 2 * kept] = 5;
        kept += 1;
    }
    core.s[BRANCHES] = kept as i64;
    core.s[PC] = next;
    core.s[CYCLES] += cycles;
    let now = core.s[CYCLES];
    let mut kept = 0;
    for i in 0..core.s[SATS] as usize {
        let ready = core.s[SATS + 1 + i];
        if ready <= now {
            core.s[CSR] |= 0x200;
        } else {
            core.s[SATS + 1 + kept] = ready;
            kept += 1;
        }
    }
    core.s[SATS] = kept as i64;
    let mut kept = 0;
    for i in 0..core.s[LOADS] as usize {
        let at = LOADS + 1 + 3 * i;
        let (ready, reg, v) = (core.s[at], core.s[at + 1], core.s[at + 2]);
        if ready <= now {
            core.s[REGS + reg as usize] = v;
        } else {
            let to = LOADS + 1 + 3 * kept;
            core.s[to] = ready;
            core.s[to + 1] = reg;
            core.s[to + 2] = v;
            kept += 1;
        }
    }
    core.s[LOADS] = kept as i64;
    Some(returned)
}
