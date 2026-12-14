//! Byte-oriented PMS-TC kernels. The caller owns all streaming state.

use std::slice;

/// `input` and `out` are disjoint buffers of `n` bytes.
#[no_mangle]
pub unsafe extern "C" fn oa_scramble(
    n: usize,
    input: *const u8,
    out: *mut u8,
    mut state: u32,
    descramble: i32,
) -> u32 {
    let input = slice::from_raw_parts(input, n);
    let out = slice::from_raw_parts_mut(out, n);
    for (&byte, dst) in input.iter().zip(out) {
        let taps = ((state >> 10) ^ (state >> 15)) as u8;
        *dst = byte ^ taps.reverse_bits();
        let line = if descramble != 0 { byte } else { *dst };
        state = ((state << 8) | u32::from(line.reverse_bits())) & 0x7fffff;
    }
    state
}

// Byte j of an I-byte block is delayed by (D - 1) * j. The longest
// delay is span - 1, so a ring of span bytes covers all outstanding slots.
#[inline]
fn arrival(index: usize, block: usize, step: usize) -> usize {
    index + step * (index % block)
}

/// The caller supplies disjoint buffers: `input` and `out` of `n` bytes,
/// and a zero-initialized `ring` of `1 + (block - 1) * step` bytes reused
/// between calls. `block` is positive and coprime to `step + 1`.
#[no_mangle]
pub unsafe extern "C" fn oa_vdsl_interleave(
    n: usize,
    input: *const u8,
    out: *mut u8,
    ring: *mut u8,
    block: usize,
    step: usize,
    first: usize,
) {
    let input = slice::from_raw_parts(input, n);
    let out = slice::from_raw_parts_mut(out, n);
    let span = 1 + (block - 1) * step;
    let ring = slice::from_raw_parts_mut(ring, span);
    for (offset, (&byte, dst)) in input.iter().zip(out).enumerate() {
        let index = first + offset;
        ring[arrival(index, block, step) % span] = byte;
        *dst = std::mem::take(&mut ring[index % span]);
    }
}

/// Like `oa_vdsl_interleave`, except `out` accommodates `n + span - 1`
/// bytes (including any bytes held from previous calls). `next` is the first
/// byte not yet released; `first` is the index of `input[0]` on the line.
/// Returns the number of output bytes produced.
#[no_mangle]
pub unsafe extern "C" fn oa_vdsl_deinterleave(
    n: usize,
    input: *const u8,
    out: *mut u8,
    ring: *mut u8,
    block: usize,
    step: usize,
    first: usize,
    mut next: usize,
) -> usize {
    let input = slice::from_raw_parts(input, n);
    let span = 1 + (block - 1) * step;
    let ring = slice::from_raw_parts_mut(ring, span);
    let out = slice::from_raw_parts_mut(out, n + span - 1);
    let mut source = arrival(next, block, step);
    let mut produced = 0;
    for (offset, &byte) in input.iter().enumerate() {
        let index = first + offset;
        ring[index % span] = byte;
        while source <= index {
            out[produced] = ring[source % span];
            produced += 1;
            next += 1;
            source = arrival(next, block, step);
        }
    }
    produced
}
