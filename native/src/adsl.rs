//! Kernels for the G.992 benches: the Wei trellis code (trellis.py), the
//! Reed-Solomon code (rs.py), the CRC-8 (gdmt_data.py) and the line's
//! Gaussian noise (random.Random.gauss). Each reproduces the Python
//! arithmetic exactly, including CPython's complex-by-float rounding.

use std::slice;

/// gdmt_data.constellation for b = 0..15, as flat tables built by dmt.py.
#[repr(C)]
pub struct Constellations {
    points: *const i16,     // (x, y) per label, b-bit labels from points_at[b]
    points_at: *const u32,  // index of label 0 of each b, in (x, y) pairs
    scale: *const f64,
    limit: *const i32,
    grid: *const i32,       // label at (x, y), or -1; (2 limit + 1)² per b
    grid_at: *const u32,
}

impl Constellations {
    unsafe fn point(&self, b: usize, label: u32) -> (i32, i32) {
        let i = 2 * (*self.points_at.add(b) as usize + label as usize);
        (*self.points.add(i) as i32, *self.points.add(i + 1) as i32)
    }

    unsafe fn label(&self, b: usize, x: i64, y: i64) -> Option<u32> {
        let l = *self.limit.add(b) as i64;
        if x < -l || x > l || y < -l || y > l {
            return None;
        }
        let w = 2 * l + 1;
        let v = *self.grid.add(*self.grid_at.add(b) as usize + ((y + l) * w + (x + l)) as usize);
        if v < 0 { None } else { Some(v as u32) }
    }
}

const FORCED: usize = 2;

fn next_state(s: u32, u1: u32, u2: u32) -> u32 {
    let (s0, s1, s2, s3) = (s & 1, (s >> 1) & 1, (s >> 2) & 1, (s >> 3) & 1);
    (s1 ^ s3 ^ u1) | (s2 ^ u2) << 1 | s0 << 2 | s1 << 3
}

fn cosets(u0: u32, u1: u32, u2: u32, u3: u32) -> (u32, u32) {
    ((u1 ^ u3) << 1 | u3, (u0 ^ u1 ^ u2 ^ u3) << 1 | (u2 ^ u3))
}

fn snap(value: f64, residue: i64, limit: i64) -> i64 {
    let low = -limit + (residue + limit).rem_euclid(4);
    let high = limit - (limit - residue).rem_euclid(4);
    let q = ((value - residue as f64) / 4.0).round_ties_even().clamp(-1e12, 1e12) as i64;
    low.max(high.min(4 * q + residue))
}

#[inline(always)]
fn sq(v: f64) -> f64 {
    v * v
}

/// trellis._nearest: per 2-D coset, (squared distance, label).
unsafe fn nearest(c: &Constellations, re: f64, im: f64, b: usize) -> [(f64, u32); 4] {
    let scale = *c.scale.add(b);
    let limit = *c.limit.add(b) as i64;
    let (px, py) = (re / scale, im / scale);
    let mut out = [(f64::INFINITY, 0u32); 4];
    for (k, slot) in out.iter_mut().enumerate() {
        let (rx, ry) = (if k & 2 != 0 { 3 } else { 1 }, if k & 1 != 0 { 3 } else { 1 });
        let (x0, y0) = (snap(px, rx, limit), snap(py, ry, limit));
        if let Some(l) = c.label(b, x0, y0) {
            *slot = (sq(x0 as f64 - px) + sq(y0 as f64 - py), l);
            continue;
        }
        let mut best: Option<(f64, u32)> = None;
        for reach in [1i64, 2, 4, 8] {
            for dx in -reach..=reach {
                for dy in -reach..=reach {
                    let (x, y) = (x0 + 4 * dx, y0 + 4 * dy);
                    if let Some(l) = c.label(b, x, y) {
                        let d = sq(x as f64 - px) + sq(y as f64 - py);
                        if best.map_or(true, |(bd, _)| d < bd) {
                            best = Some((d, l));
                        }
                    }
                }
            }
            if best.is_some() {
                break;
            }
        }
        if best.is_none() {
            // Beyond a corner of a large cross constellation: the nearest
            // point of the whole coset, lowest label on a tie (as trellis.py).
            for label in 0..1u32 << b {
                let (x, y) = c.point(b, label);
                if (x as i64).rem_euclid(4) == rx && (y as i64).rem_euclid(4) == ry {
                    let d = sq(x as f64 - px) + sq(y as f64 - py);
                    if best.map_or(true, |(bd, _)| d < bd) {
                        best = Some((d, label));
                    }
                }
            }
        }
        if let Some(v) = best {
            *slot = v;
        }
    }
    out
}

/// CPython's complex / float: (a.real + a.imag·0) / d, (a.imag - a.real·0) / d.
#[inline(always)]
fn cdiv(re: f64, im: f64, d: f64) -> (f64, f64) {
    let ratio = 0.0 / d;
    let denom = d + 0.0 * ratio;
    ((re + im * ratio) / denom, (im - re * ratio) / denom)
}

/// CPython's complex * float: (re·g - im·0, re·0 + im·g).
#[inline(always)]
fn cmul(re: f64, im: f64, g: f64) -> (f64, f64) {
    (re * g - im * 0.0, re * 0.0 + im * g)
}

/// trellis.decode_bits: Viterbi decoding of one DMT symbol's 4-D symbols.
/// Per 4-D symbol: bits `x` (0 for a (0, y) pair) and `y`, the received
/// points `z` (x then y, interleaved; x ignored when x = 0) and the divisors
/// `div` (gain / 512 of each tone). Writes the data bits little-endian into
/// `out` (zeroed, room for 4 bytes per 4-D symbol) and returns their count.
///
/// # Safety
/// `x`, `y` hold n values, `z` 4n, `div` 2n.
#[no_mangle]
pub unsafe extern "C" fn oa_trellis_decode(c: *const Constellations, n: usize, x: *const u8,
                                           y: *const u8, z: *const f64, div: *const f64,
                                           out: *mut u8) -> usize {
    let c = &*c;
    let (xs, ys) = (slice::from_raw_parts(x, n), slice::from_raw_parts(y, n));
    let z = slice::from_raw_parts(z, 4 * n);
    let div = slice::from_raw_parts(div, 2 * n);
    let mut metrics = [f64::INFINITY; 16];
    metrics[0] = 0.0;
    // Per 4-D symbol and next state: (state, u1, u2, u3, v, w).
    let mut history: Vec<[(u8, u8, u8, u8, u32, u32); 16]> = Vec::with_capacity(n);
    for g in 0..n {
        let (bx, by) = (xs[g] as usize, ys[g] as usize);
        let dv = if bx != 0 {
            let (re, im) = cdiv(z[4 * g], z[4 * g + 1], div[2 * g]);
            nearest(c, re, im, bx)
        } else {
            [(0.0, 0); 4]
        };
        let (re, im) = cdiv(z[4 * g + 2], z[4 * g + 3], div[2 * g + 1]);
        let dw = nearest(c, re, im, by);
        let last = g + FORCED >= n;
        let mut new = [f64::INFINITY; 16];
        let mut back = [(0u8, 0u8, 0u8, 0u8, 0u32, 0u32); 16];
        for s in 0..16u32 {
            let here = metrics[s as usize];
            if here == f64::INFINITY {
                continue;
            }
            for u1 in 0..2u32 {
                for u2 in 0..2u32 {
                    if last && (u1, u2) != (((s >> 1) ^ (s >> 3)) & 1, (s >> 2) & 1) {
                        continue;
                    }
                    let t = next_state(s, u1, u2) as usize;
                    let (metric, u3, v, w);
                    if bx == 0 {
                        if u1 != 0 {
                            continue;
                        }
                        let (_, cw) = cosets(s & 1, u1, u2, 0);
                        metric = dw[cw as usize].0;
                        u3 = 0;
                        v = 0;
                        w = dw[cw as usize].1;
                    } else {
                        let (av, aw) = cosets(s & 1, u1, u2, 0);
                        let (bv, bw) = cosets(s & 1, u1, u2, 1);
                        let ma = dv[av as usize].0 + dw[aw as usize].0;
                        let mb = dv[bv as usize].0 + dw[bw as usize].0;
                        if ma <= mb {
                            metric = ma; u3 = 0; v = dv[av as usize].1; w = dw[aw as usize].1;
                        } else {
                            metric = mb; u3 = 1; v = dv[bv as usize].1; w = dw[bw as usize].1;
                        }
                    }
                    let total = here + metric;
                    if total < new[t] {
                        new[t] = total;
                        back[t] = (s as u8, u1 as u8, u2 as u8, u3, v, w);
                    }
                }
            }
        }
        metrics = new;
        history.push(back);
    }

    let mut decisions = vec![(0u32, 0u32, 0u32, 0u32, 0u32); n];
    let mut state = 0usize;
    for g in (0..n).rev() {
        let (s, u1, u2, u3, v, w) = history[g][state];
        decisions[g] = (u1 as u32, u2 as u32, u3 as u32, v, w);
        state = s as usize;
    }

    let mut shift = 0usize;
    let mut put = |bit: u32| {
        if bit != 0 {
            *out.add(shift / 8) |= 1 << (shift % 8);
        }
        shift += 1;
    };
    let mut u = [0u32; 40];
    for g in 0..n {
        let (bx, by) = (xs[g] as usize, ys[g] as usize);
        let (u1, u2, u3, v, w) = decisions[g];
        let last = g + FORCED >= n;
        let zp = if bx == 0 { by + 1 } else { bx + by - 1 };
        u[..=zp].fill(0);
        u[1] = u1;
        u[2] = u2;
        u[3] = u3;
        for j in 2..bx {
            u[j + 2] = (v >> j) & 1;
        }
        for j in 2..by {
            u[zp - by + 1 + j] = (w >> j) & 1;
        }
        if bx == 0 {
            put(u[2]);
            for i in 2..by {
                put(u[i + 2]);
            }
        } else {
            for &bit in &u[if last { 3 } else { 1 }..=zp] {
                put(bit);
            }
        }
    }
    shift
}

/// trellis.encode_bits: the constellation points of one DMT symbol from its
/// data bits (`stream`, little-endian). Per 4-D symbol: bits `x` (0 for a
/// (0, y) pair) and `y` and the tones' gains; writes the points (x then y,
/// interleaved) into `out`. Returns 0, or 1 if the code does not end in
/// state 0.
///
/// # Safety
/// `x`, `y` hold n values, `gain` 2n, `out` 4n; `stream` `nstream` bytes.
#[no_mangle]
pub unsafe extern "C" fn oa_trellis_encode(c: *const Constellations, n: usize, x: *const u8,
                                           y: *const u8, gain: *const f64, stream: *const u8,
                                           nstream: usize, out: *mut f64) -> i32 {
    let c = &*c;
    let (xs, ys) = (slice::from_raw_parts(x, n), slice::from_raw_parts(y, n));
    let gain = slice::from_raw_parts(gain, 2 * n);
    let stream = slice::from_raw_parts(stream, nstream);
    let out = slice::from_raw_parts_mut(out, 4 * n);
    let mut pos = 0usize;
    let mut take = |count: usize| -> u32 {
        let mut t = 0u32;
        for i in 0..count {
            let p = pos + i;
            if p / 8 < stream.len() && (stream[p / 8] >> (p % 8)) & 1 != 0 {
                t |= 1 << i;
            }
        }
        pos += count;
        t
    };
    let place = |b: usize, label: u32, g: f64| -> (f64, f64) {
        let (px, py) = c.point(b, label);
        let (re, im) = cmul(px as f64, py as f64, *c.scale.add(b));   // modulate
        let (re, im) = cmul(re, im, g);                                // * gain
        cdiv(re, im, 512.0)                                            // / 512
    };
    let mut state = 0u32;
    let mut u = [0u32; 40];
    for g in 0..n {
        let (bx, by) = (xs[g] as usize, ys[g] as usize);
        let last = g + FORCED >= n;
        let zp;
        if bx == 0 {
            zp = by + 1;
            let count = by - 1;
            let t = take(count);
            u[..=zp].fill(0);
            u[2] = t & 1;
            for i in 2..=count {
                u[i + 2] = (t >> (i - 1)) & 1;
            }
        } else {
            zp = bx + by - 1;
            let count = if last { zp - 2 } else { zp };
            let t = take(count);
            u[..=zp].fill(0);
            let first = if last { 3 } else { 1 };
            for i in first..=zp {
                u[i] = (t >> (i - first)) & 1;
            }
            if last {
                u[1] = ((state >> 1) ^ (state >> 3)) & 1;
                u[2] = (state >> 2) & 1;
            }
        }
        u[0] = state & 1;
        let mut v = if bx != 0 { (u[1] ^ u[3]) << 1 | u[3] } else { 0 };
        for j in 2..bx {
            v |= u[j + 2] << j;
        }
        let mut w = (u[0] ^ u[1] ^ u[2] ^ u[3]) << 1 | (u[2] ^ u[3]);
        for j in 2..by {
            w |= u[zp - by + 1 + j] << j;
        }
        if bx != 0 {
            let (re, im) = place(bx, v, gain[2 * g]);
            out[4 * g] = re;
            out[4 * g + 1] = im;
        }
        let (re, im) = place(by, w, gain[2 * g + 1]);
        out[4 * g + 2] = re;
        out[4 * g + 3] = im;
        state = next_state(state, u[1], u[2]);
    }
    (state != 0) as i32
}

// --- Reed-Solomon over GF(256), x^8 + x^4 + x^3 + x^2 + 1 ---------------------------

struct Gf {
    exp: [u8; 512],
    log: [u16; 256],
}

const fn gf() -> Gf {
    let mut exp = [0u8; 512];
    let mut log = [0u16; 256];
    let mut x: u32 = 1;
    let mut i = 0;
    while i < 255 {
        exp[i] = x as u8;
        log[x as usize] = i as u16;
        x <<= 1;
        if x & 0x100 != 0 {
            x ^= 0x11D;
        }
        i += 1;
    }
    while i < 512 {
        exp[i] = exp[i - 255];
        i += 1;
    }
    Gf { exp, log }
}

static GF: Gf = gf();

#[inline(always)]
fn gmul(a: u8, b: u8) -> u8 {
    if a == 0 || b == 0 { 0 } else { GF.exp[GF.log[a as usize] as usize + GF.log[b as usize] as usize] }
}

/// rs.encode: the r check bytes of `message` for generator `g` (r + 1
/// coefficients, highest order first).
///
/// # Safety
/// `message` holds n bytes, `g` r + 1, `out` r.
#[no_mangle]
pub unsafe extern "C" fn oa_rs_encode(n: usize, message: *const u8, r: usize, g: *const u8,
                                      out: *mut u8) {
    let message = slice::from_raw_parts(message, n);
    let g = slice::from_raw_parts(g, r + 1);
    let rem = slice::from_raw_parts_mut(out, r);
    rem.fill(0);
    for &byte in message {
        let feedback = byte ^ rem[0];
        rem.copy_within(1.., 0);
        rem[r - 1] = 0;
        if feedback != 0 {
            for j in 0..r {
                rem[j] ^= gmul(feedback, g[j + 1]);
            }
        }
    }
}

/// rs.decode's syndromes S_j = C(α^j), j < r. Returns whether any is non-zero.
///
/// # Safety
/// `word` holds n bytes, `out` r.
#[no_mangle]
pub unsafe extern "C" fn oa_rs_syndromes(n: usize, word: *const u8, r: usize, out: *mut u8) -> i32 {
    let word = slice::from_raw_parts(word, n);
    let out = slice::from_raw_parts_mut(out, r);
    let mut any = 0;
    for j in 0..r {
        let root = GF.exp[j];
        let mut s = 0u8;
        for &byte in word {
            s = gmul(s, root) ^ byte;
        }
        out[j] = s;
        any |= (s != 0) as i32;
    }
    any
}

/// gdmt_data.crc8: G(D) = D^8 + D^4 + D^3 + D^2 + 1, bytes LSB first;
/// returns the register before gdmt_data's final bit reversal.
///
/// # Safety
/// `data` holds n bytes.
#[no_mangle]
pub unsafe extern "C" fn oa_crc8(n: usize, data: *const u8) -> u32 {
    let mut register: u32 = 0;
    for &byte in slice::from_raw_parts(data, n) {
        for i in 0..8 {
            let feedback = ((register >> 7) ^ (byte as u32 >> i)) & 1;
            register = (register << 1) & 0xFF;
            if feedback != 0 {
                register ^= 0x1D;
            }
        }
    }
    register
}

// --- random.Random.gauss ------------------------------------------------------------

/// CPython's Mersenne Twister state: 624 words and the index (getstate()[1]).
struct Mt<'a> {
    mt: &'a mut [u32],
}

impl Mt<'_> {
    fn next(&mut self) -> u32 {
        const N: usize = 624;
        const M: usize = 397;
        if self.mt[N] as usize >= N {
            for k in 0..N {
                let y = (self.mt[k] & 0x8000_0000) | (self.mt[(k + 1) % N] & 0x7fff_ffff);
                let mut v = self.mt[(k + M) % N] ^ (y >> 1);
                if y & 1 != 0 {
                    v ^= 0x9908_b0df;
                }
                self.mt[k] = v;
            }
            self.mt[N] = 0;
        }
        let mut y = self.mt[self.mt[N] as usize];
        self.mt[N] += 1;
        y ^= y >> 11;
        y ^= (y << 7) & 0x9d2c_5680;
        y ^= (y << 15) & 0xefc6_0000;
        y ^ (y >> 18)
    }

    fn random(&mut self) -> f64 {
        let a = (self.next() >> 5) as f64;
        let b = (self.next() >> 6) as f64;
        (a * 67108864.0 + b) * (1.0 / 9007199254740992.0)
    }
}

/// `out[i] = g·x[i] + random.gauss(0, sigma)` for a Random whose state
/// (`state`, 625 words, updated) and pending gauss_next (`next`, NaN for
/// None, updated) dmt.py moves in and out.
///
/// # Safety
/// `x` and `out` hold n values, `state` 625, `next` one.
#[no_mangle]
pub unsafe extern "C" fn oa_gauss_add(n: usize, x: *const f64, g: f64, sigma: f64,
                                      state: *mut u32, next: *mut f64, out: *mut f64) {
    let mut mt = Mt { mt: slice::from_raw_parts_mut(state, 625) };
    let x = slice::from_raw_parts(x, n);
    let out = slice::from_raw_parts_mut(out, n);
    let mut pending = *next;
    const TWOPI: f64 = 2.0 * std::f64::consts::PI;
    for i in 0..n {
        let gx = g * x[i];
        let z = if pending.is_nan() {
            let x2pi = mt.random() * TWOPI;
            let g2rad = (-2.0 * (1.0 - mt.random()).ln()).sqrt();
            // Separate sin and cos calls, as CPython makes: LLVM would
            // otherwise fuse them into a sincos that rounds differently.
            pending = std::hint::black_box(x2pi).sin() * g2rad;
            x2pi.cos() * g2rad
        } else {
            let z = pending;
            pending = f64::NAN;
            z
        };
        out[i] = gx + (0.0 + z * sigma);
    }
    *next = pending;
}

// --- Clocked receive sampling (gdmt_init.Line.read_clocked) -------------------------

/// The waveforms a clocked read may sample (clock_recovery.Waveform), by
/// wire-time start; `grid` is each one's oversampled grid (4N + 7 values).
#[repr(C)]
pub struct Sources {
    count: usize,
    start: *const f64,
    length: *const f64,
    grid: *const *const f64,
    clip: *const f64,      // NaN: no clipping
}

/// clock_recovery.Waveform.sample at fractional `offset` from the prefix start.
unsafe fn wave(grid: &[f64], length: f64, n: usize, weights: &[f64], clip: f64, offset: f64)
               -> f64 {
    let up = 4.0;
    let span = (4 * n) as f64;
    let prefix = length - n as f64;
    let mut position = ((offset - prefix) * up) % span;
    if position != 0.0 {
        if (span < 0.0) != (position < 0.0) {
            position += span;
        }
    } else {
        position = 0.0;
    }
    let mut index = position.floor();
    let mut phase = ((position - index) * 4096.0).round_ties_even();
    if phase == 4096.0 {
        index = (index + 1.0) % span;
        phase = 0.0;
    }
    let (index, phase) = (index as usize, phase as usize);
    let w = &weights[8 * phase..8 * phase + 8];
    let mut value = 0.0;
    for j in 0..8 {
        if index + j >= grid.len() {
            break;
        }
        value += grid[index + j] * w[j];
    }
    if !clip.is_nan() {
        if !(value < clip) {
            value = clip;
        }
        if !(value > -clip) {
            value = -clip;
        }
    }
    value
}

/// The raw samples of a clocked read, before gain, noise and AGC: sample
/// `first + i` at `taken + start + (first + i)·step` from the waveform that
/// covers it, or by linear interpolation of `buf` (the samples from the
/// read position on), zero inside an outage. Returns -1 if `buf` is too
/// short (Python's code raises there).
///
/// # Safety
/// `weights` holds 4096·8 values, `outages` 2 noutages, `out` count.
#[no_mangle]
pub unsafe extern "C" fn oa_clocked_samples(n: usize, first: usize, count: usize, start: f64,
                                            step: f64, taken: f64, sources: *const Sources,
                                            weights: *const f64, buf: *const f64, nbuf: usize,
                                            noutages: usize, outages: *const f64,
                                            out: *mut f64) -> i32 {
    let src = &*sources;
    let starts = slice::from_raw_parts(src.start, src.count);
    let lengths = slice::from_raw_parts(src.length, src.count);
    let grids = slice::from_raw_parts(src.grid, src.count);
    let clips = slice::from_raw_parts(src.clip, src.count);
    let weights = slice::from_raw_parts(weights, 4096 * 8);
    let buf = slice::from_raw_parts(buf, nbuf);
    let outages = slice::from_raw_parts(outages, 2 * noutages);
    let out = slice::from_raw_parts_mut(out, count);
    let mut s = 0;
    for i in 0..count {
        let offset = start + (first + i) as f64 * step;
        let at = taken + offset;
        while s < src.count && at >= starts[s] + lengths[s] {
            s += 1;
        }
        let mut sample = if s < src.count && at >= starts[s] {
            let grid = slice::from_raw_parts(grids[s], 4 * n + 7);
            wave(grid, lengths[s], n, weights, clips[s], at - starts[s])
        } else {
            let index = offset.floor();
            if index < 0.0 || index as usize + 1 >= nbuf {
                return -1;
            }
            let (x, y) = (buf[index as usize], buf[index as usize + 1]);
            x + (y - x) * (offset - index)
        };
        for o in outages.chunks_exact(2) {
            if o[0] <= at && at < o[1] {
                sample = 0.0;
                break;
            }
        }
        out[i] = sample;
    }
    0
}
