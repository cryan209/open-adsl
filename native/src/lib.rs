//! Native DSP kernels for the open-adsl bench.
//!
//! dmt.py loads this library with ctypes and falls back to its own Python
//! code when it is absent. The kernels reproduce the Python results bit for
//! bit: the caller passes the bit-reversal order and twiddles that
//! `dmt._plan` computed, and every operation follows CPython's own order
//! (complex products as `(ac - bd, ad + bc)`, float times complex as a
//! complex product with a zero imaginary part).
//!
//! How CPython rounds that product depends on how it was compiled: Apple
//! clang contracts it into fused multiply-adds on arm64, `(fma(a, c, -(b d)),
//! fma(a, d, b c))`, while other builds round each product. Rust never
//! contracts on its own, so every kernel takes `fused` to pick one, and
//! dmt.py picks the one that matches its own interpreter.
//!
//! No dependencies: a plain C ABI, so building needs only `cargo`.

use std::slice;

mod adsl;
mod c62x;
mod mips;
mod transport;
pub use adsl::*;
pub use c62x::*;
pub use mips::*;
pub use transport::*;

#[derive(Clone, Copy)]
struct C {
    re: f64,
    im: f64,
}

#[inline(always)]
fn mul<const FUSED: bool>(a: C, b: C) -> C {
    if FUSED {
        C {
            re: a.re.mul_add(b.re, -(a.im * b.im)),
            im: a.re.mul_add(b.im, a.im * b.re),
        }
    } else {
        C {
            re: a.re * b.re - a.im * b.im,
            im: a.re * b.im + a.im * b.re,
        }
    }
}

/// Radix-2 decimation in time over `a`, already in bit-reversed order.
/// `tw` holds each stage's twiddles in turn (1, 2, 4, ... n/2 of them),
/// interleaved re/im, n - 1 in all.
fn butterflies<const FUSED: bool>(a: &mut [C], tw: &[f64]) {
    let n = a.len();
    let mut size = 2;
    let mut offset = 0;
    while size <= n {
        let half = size / 2;
        let stage = &tw[2 * offset..2 * (offset + half)];
        let mut start = 0;
        while start < n {
            for j in 0..half {
                let (lo, hi) = (start + j, start + j + half);
                let w = C { re: stage[2 * j], im: stage[2 * j + 1] };
                let v = mul::<FUSED>(a[hi], w);
                a[hi] = C { re: a[lo].re - v.re, im: a[lo].im - v.im };
                a[lo] = C { re: a[lo].re + v.re, im: a[lo].im + v.im };
            }
            start += size;
        }
        offset += half;
        size *= 2;
    }
}

/// Load `input` (n reals, or n interleaved complex values) in bit-reversed
/// order and transform it.
unsafe fn transform(n: usize, input: *const f64, complex: bool, rev: *const u32,
                    tw: *const f64, fused: bool) -> Vec<C> {
    let rev = slice::from_raw_parts(rev, n);
    let tw = slice::from_raw_parts(tw, 2 * (n - 1));
    let mut a = Vec::with_capacity(n);
    if complex {
        let x = slice::from_raw_parts(input, 2 * n);
        for &r in rev {
            let r = r as usize;
            a.push(C { re: x[2 * r], im: x[2 * r + 1] });
        }
    } else {
        let x = slice::from_raw_parts(input, n);
        for &r in rev {
            a.push(C { re: x[r as usize], im: 0.0 });
        }
    }
    if fused {
        butterflies::<true>(&mut a, tw);
    } else {
        butterflies::<false>(&mut a, tw);
    }
    a
}

/// Unnormalised forward DFT, as `dmt.float_fft`: `out` gets n interleaved
/// complex values.
///
/// # Safety
/// `input` holds n reals (or 2n values when `complex` is nonzero), `rev` n
/// indices below n, `tw` 2(n - 1) values and `out` room for 2n; n is a power
/// of two of at least 2. `fused` selects the rounding of complex products.
#[no_mangle]
pub unsafe extern "C" fn oa_fft(n: usize, input: *const f64, complex: i32, rev: *const u32,
                                tw: *const f64, fused: i32, out: *mut f64) {
    let a = transform(n, input, complex != 0, rev, tw, fused != 0);
    let out = slice::from_raw_parts_mut(out, 2 * n);
    for (k, v) in a.iter().enumerate() {
        out[2 * k] = v.re;
        out[2 * k + 1] = v.im;
    }
}

/// `dmt.spectrum`: the DFT of n reals with every bin times `factor` (2/n),
/// computed as CPython multiplies a float by a complex.
///
/// # Safety
/// As for `oa_fft` with real input.
#[no_mangle]
pub unsafe extern "C" fn oa_spectrum(n: usize, input: *const f64, factor: f64,
                                     rev: *const u32, tw: *const f64, fused: i32,
                                     out: *mut f64) {
    let a = transform(n, input, false, rev, tw, fused != 0);
    let out = slice::from_raw_parts_mut(out, 2 * n);
    let f = C { re: factor, im: 0.0 };
    for (k, v) in a.iter().enumerate() {
        let p = if fused != 0 { mul::<true>(f, *v) } else { mul::<false>(f, *v) };
        out[2 * k] = p.re;
        out[2 * k + 1] = p.im;
    }
}

/// `dmt.synthesize` after the bins are placed: the real parts of the DFT
/// of n interleaved complex values, each times `scale`.
///
/// # Safety
/// As for `oa_fft` with complex input; `out` has room for n.
#[no_mangle]
pub unsafe extern "C" fn oa_synthesize(n: usize, input: *const f64, scale: f64,
                                       rev: *const u32, tw: *const f64, fused: i32,
                                       out: *mut f64) {
    let a = transform(n, input, true, rev, tw, fused != 0);
    let out = slice::from_raw_parts_mut(out, n);
    for (k, v) in a.iter().enumerate() {
        out[k] = scale * v.re;
    }
}

// --- Line -----------------------------------------------------------------------------

/// `out[i] = clean[i] + noise[i]`: noise added to a sent stretch of samples.
///
/// # Safety
/// Each pointer holds n values.
#[no_mangle]
pub unsafe extern "C" fn oa_add(n: usize, clean: *const f64, noise: *const f64, out: *mut f64) {
    let (a, b) = (slice::from_raw_parts(clean, n), slice::from_raw_parts(noise, n));
    let out = slice::from_raw_parts_mut(out, n);
    for i in 0..n {
        out[i] = a[i] + b[i];
    }
}

/// `out[i] = sum(taps[j] * x[m - 1 + i - j])`, added in order of j, as
/// `dmt.python_fir` does: x holds the m - 1 samples before the first output.
///
/// # Safety
/// x holds m - 1 + n values, taps m, out n.
#[no_mangle]
pub unsafe extern "C" fn oa_fir(n: usize, x: *const f64, m: usize, taps: *const f64, out: *mut f64) {
    let (x, taps) = (slice::from_raw_parts(x, m - 1 + n), slice::from_raw_parts(taps, m));
    let out = slice::from_raw_parts_mut(out, n);
    out.fill(0.0);
    for (j, &h) in taps.iter().enumerate() {
        for (o, v) in out.iter_mut().zip(&x[m - 1 - j..]) {
            *o += h * v;
        }
    }
}

// --- G.993.2 SOC symbols (vdsl2_soc.py) -----------------------------------------------

/// The quadrant scrambler's rotations as CPython holds them (vdsl2_soc._TURN:
/// 1, 1j, -1, -1j, with -1j = complex(-0.0, -1.0)), by (d2i, d2i+1).
const TURN: [[C; 2]; 2] = [
    [C { re: 1.0, im: 0.0 }, C { re: 0.0, im: 1.0 }],      // 00, 01
    [C { re: -0.0, im: -1.0 }, C { re: -1.0, im: 0.0 }],   // 10, 11
];

/// Slot of each subcarrier index mod 10 in Tables 12-37 and 12-66/67 (one
/// and two SOC octets per symbol), or -1 for 00.
const PAIRS: [[i8; 10]; 2] = [
    [-1, 0, -1, 1, -1, 2, -1, 3, -1, -1],
    [-1, 0, 1, 2, 3, -1, 4, 5, 6, 7],
];

#[inline(always)]
fn turn(prbs: &[u8], start: usize, k: usize) -> C {
    let p = prbs.len();
    TURN[prbs[(start + 2 * k) % p] as usize][prbs[(start + 2 * k + 1) % p] as usize]
}

/// `rotation.conjugate()` as CPython gives it: 1 and -1 are ints there, so
/// their conjugates keep a +0.0 imaginary part.
const TURN_CONJUGATE: [[C; 2]; 2] = [
    [C { re: 1.0, im: 0.0 }, C { re: 0.0, im: -1.0 }],
    [C { re: -0.0, im: 1.0 }, C { re: -1.0, im: 0.0 }],
];

#[inline(always)]
fn turn_conjugate(prbs: &[u8], start: usize, k: usize) -> C {
    let p = prbs.len();
    TURN_CONJUGATE[prbs[(start + 2 * k) % p] as usize][prbs[(start + 2 * k + 1) % p] as usize]
}

#[inline(always)]
fn point(v: u32) -> C {
    C { re: (1 - 2 * (v >> 1) as i32) as f64, im: (1 - 2 * (v & 1) as i32) as f64 }
}

#[inline(always)]
fn real(x: f64) -> C {
    C { re: x, im: 0.0 }
}

fn medley_body<const FUSED: bool>(n: usize, tones: &[u32], word: u32, count: usize,
                                  prbs: &[u8], start: usize, amp: &[f64], gain: &[f64])
                                  -> Vec<C> {
    // Bins in bit-reversed order come later; first the IDFT input, conjugated.
    let pairs = &PAIRS[count - 1];
    let mut z = vec![C { re: 0.0, im: 0.0 }; n];
    for (i, &k) in tones.iter().enumerate() {
        let k = k as usize;
        let slot = pairs[k % 10];
        let v = if slot < 0 { 0 } else { (word >> (2 * slot as u32)) & 3 };
        let x = mul::<FUSED>(point(v), turn(prbs, start, k));     // medley()
        let x = mul::<FUSED>(x, real(amp[i]));                     // Endpoint.medley
        let x = mul::<FUSED>(x, real(gain[i]));                    // StreamLine._synth
        z[k] = C { re: x.re, im: -x.im };                          // synthesize()
    }
    z
}

/// One O/R-P-MEDLEY symbol as the line sends it, cyclic prefix first: the
/// SOC octets (`word`, little-endian, `count` of them) on 4-QAM on `tones`,
/// rotated by the quadrant scrambler from bit `start`, times the transmit
/// amplitude and the loop gain per subcarrier, then the real IDFT times
/// `scale`. The same arithmetic as vdsl2_soc.medley, Endpoint.medley,
/// StreamLine._synth and dmt.synthesize.
///
/// # Safety
/// `tones`, `amp` and `gain` hold `ntones` values (subcarriers below n/2),
/// `prbs` `nprbs` bits, `rev` and `tw` as for `oa_fft`, `out` n + prefix.
#[no_mangle]
pub unsafe extern "C" fn oa_medley_symbol(n: usize, prefix: usize, ntones: usize,
                                          tones: *const u32, word: u32, count: usize,
                                          prbs: *const u8, nprbs: usize, start: usize,
                                          amp: *const f64, gain: *const f64, scale: f64,
                                          rev: *const u32, tw: *const f64, fused: i32,
                                          out: *mut f64) {
    let tones = slice::from_raw_parts(tones, ntones);
    let prbs = slice::from_raw_parts(prbs, nprbs);
    let (amp, gain) = (slice::from_raw_parts(amp, ntones), slice::from_raw_parts(gain, ntones));
    let z = if fused != 0 {
        medley_body::<true>(n, tones, word, count, prbs, start, amp, gain)
    } else {
        medley_body::<false>(n, tones, word, count, prbs, start, amp, gain)
    };
    let rev = slice::from_raw_parts(rev, n);
    let tw = slice::from_raw_parts(tw, 2 * (n - 1));
    let mut a: Vec<C> = rev.iter().map(|&r| z[r as usize]).collect();
    if fused != 0 {
        butterflies::<true>(&mut a, tw);
    } else {
        butterflies::<false>(&mut a, tw);
    }
    let out = slice::from_raw_parts_mut(out, n + prefix);
    for (k, v) in a.iter().enumerate() {
        out[prefix + k] = scale * v.re;
    }
    for i in 0..prefix {
        out[i] = out[n + i];
    }
}

/// A receiver's equalized subcarriers: the window's spectrum (as
/// dmt.spectrum) times `inverse` on each of `tones`, into `out` interleaved.
/// Returns the mean power over those subcarriers (for silence detection).
///
/// # Safety
/// `window` holds n samples, `tones` `ntones` subcarriers below n,
/// `inverse` 2 ntones values, `out` room for 2 ntones; `rev`, `tw` as for
/// `oa_fft`.
#[no_mangle]
pub unsafe extern "C" fn oa_equalize(n: usize, window: *const f64, ntones: usize,
                                     tones: *const u32, inverse: *const f64,
                                     rev: *const u32, tw: *const f64, fused: i32,
                                     out: *mut f64) -> f64 {
    let a = transform(n, window, false, rev, tw, fused != 0);
    let tones = slice::from_raw_parts(tones, ntones);
    let inverse = slice::from_raw_parts(inverse, 2 * ntones);
    let out = slice::from_raw_parts_mut(out, 2 * ntones);
    let f = real(2.0 / n as f64);
    let mut power = 0.0;
    for (i, &k) in tones.iter().enumerate() {
        let inv = C { re: inverse[2 * i], im: inverse[2 * i + 1] };
        let z = if fused != 0 {
            mul::<true>(mul::<true>(f, a[k as usize]), inv)
        } else {
            mul::<false>(mul::<false>(f, a[k as usize]), inv)
        };
        out[2 * i] = z.re;
        out[2 * i + 1] = z.im;
        let m = z.re.hypot(z.im);
        power += m * m;
    }
    if ntones == 0 { 0.0 } else { power / ntones as f64 }
}

fn read_sums<const FUSED: bool>(z: &[f64], tones: &[u32], weight: &[f64], prbs: &[u8],
                                start: usize, count: usize) -> u32 {
    let pairs = &PAIRS[count - 1];
    let mut sums = [C { re: 0.0, im: 0.0 }; 8];
    for (i, &k) in tones.iter().enumerate() {
        let k = k as usize;
        let slot = pairs[k % 10];
        if slot < 0 {
            continue;
        }
        let conj = turn_conjugate(prbs, start, k);
        let t = mul::<FUSED>(real(weight[i]), C { re: z[2 * i], im: z[2 * i + 1] });
        let t = mul::<FUSED>(t, conj);
        let s = &mut sums[slot as usize];
        *s = C { re: s.re + t.re, im: s.im + t.im };
    }
    let mut word = 0;
    for (slot, s) in sums.iter().take(4 * count).enumerate() {
        word |= (((s.re < 0.0) as u32) << 1 | (s.im < 0.0) as u32) << (2 * slot);
    }
    word
}

/// vdsl2_soc.read_medley's decision: the SOC octets (little-endian word)
/// from equalized subcarriers, each bit pair combined over its subcarriers
/// weighted by received power, with the scrambler from bit `start`.
///
/// # Safety
/// `z` holds 2 ntones values, `tones` and `weight` ntones, `prbs` nprbs.
#[no_mangle]
pub unsafe extern "C" fn oa_read_medley(ntones: usize, z: *const f64, tones: *const u32,
                                        weight: *const f64, prbs: *const u8, nprbs: usize,
                                        start: usize, count: usize, fused: i32) -> u32 {
    let (z, tones) = (slice::from_raw_parts(z, 2 * ntones), slice::from_raw_parts(tones, ntones));
    let weight = slice::from_raw_parts(weight, ntones);
    let prbs = slice::from_raw_parts(prbs, nprbs);
    if fused != 0 {
        read_sums::<true>(z, tones, weight, prbs, start, count)
    } else {
        read_sums::<false>(z, tones, weight, prbs, start, count)
    }
}

/// Library version, so dmt.py can refuse a stale build.
#[no_mangle]
pub extern "C" fn oa_version() -> u32 {
    17
}
