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

/// Library version, so dmt.py can refuse a stale build.
#[no_mangle]
pub extern "C" fn oa_version() -> u32 {
    2
}
