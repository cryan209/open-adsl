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

/// Consume a G.dmt line-byte block. A row remains in flight for at most
/// depth+1 codewords, so a depth+1 row ring suffices for partial codewords.
/// The caller provides a zeroed ring and erasure flags and keeps both between
/// calls. Completed rows are emitted at their padded width, then cleared.
/// Positions contains [next line slot, next incomplete codeword].
#[no_mangle]
pub unsafe extern "C" fn oa_gdmt_deinterleave(
    n: usize, input: *const u8, erased: i32, width: usize, depth: usize,
    inverse: usize, npads: usize, pads: *const u8, ring: *mut u8,
    flags: *mut u8, positions: *mut usize, cap: usize, out: *mut u8,
    out_flags: *mut u8,
) -> usize {
    let input = slice::from_raw_parts(input, n);
    let pads = slice::from_raw_parts(pads, npads);
    let rows = depth + 1;
    let ring = slice::from_raw_parts_mut(ring, width * rows);
    let flags = slice::from_raw_parts_mut(flags, rows);
    let pos = slice::from_raw_parts_mut(positions, 2);
    let out = slice::from_raw_parts_mut(out, cap * width);
    let out_flags = slice::from_raw_parts_mut(out_flags, cap);
    let (mut t, mut next, mut taken, mut produced) = (pos[0], pos[1], 0, 0);
    loop {
        let i = (t % width) * inverse % width;
        let offset = depth * i;
        let j = (t as isize - offset as isize) / width as isize;
        let pad = pads[j.rem_euclid(npads as isize) as usize] as usize;
        if i >= pad {
            if taken == n {
                break;
            }
            if j >= next as isize {
                let row = j as usize % rows;
                ring[row * width + i] = input[taken];
                flags[row] |= (erased != 0) as u8;
            }
            taken += 1;
        }
        t += 1;
        if t > next * width + depth * (width - 1) {
            let row = next % rows;
            let ready = &mut ring[row * width..(row + 1) * width];
            out[produced * width..(produced + 1) * width].copy_from_slice(ready);
            ready.fill(0);
            out_flags[produced] = std::mem::take(&mut flags[row]);
            next += 1;
            produced += 1;
        }
    }
    pos[0] = t;
    pos[1] = next;
    produced
}

/// Interleave one G.dmt codeword. The caller supplies a persistent zeroed ring
/// spanning depth+1 rows and an output buffer of width bytes.
#[no_mangle]
pub unsafe extern "C" fn oa_gdmt_interleave(
    word: *const u8, width: usize, depth: usize, inverse: usize,
    npads: usize, pads: *const u8, current: usize, ring: *mut u8, out: *mut u8,
) -> usize {
    let pads = slice::from_raw_parts(pads, npads);
    let pad = pads[current % npads] as usize;
    let word = slice::from_raw_parts(word, width - pad);
    let ring = slice::from_raw_parts_mut(ring, width * (depth + 1));
    let out = slice::from_raw_parts_mut(out, width);
    let base = current * width;
    for (i, &byte) in (pad..width).zip(word) {
        ring[(base + depth * i) % ring.len()] = byte;
    }
    let mut produced = 0;
    for t in base..base + width {
        let i = (t % width) * inverse % width;
        let j = (t as isize - (depth * i) as isize) / width as isize;
        let slot = t % ring.len();
        let byte = std::mem::take(&mut ring[slot]);
        if i >= pads[j.rem_euclid(npads as isize) as usize] as usize {
            out[produced] = byte;
            produced += 1;
        }
    }
    produced
}

const fn aal5_crc_table() -> [u32; 256] {
    let mut table = [0u32; 256];
    let mut i = 0;
    while i < table.len() {
        let mut c = (i as u32) << 24;
        let mut bit = 0;
        while bit < 8 {
            c = (c << 1) ^ if c & 0x8000_0000 != 0 { 0x04c1_1db7 } else { 0 };
            bit += 1;
        }
        table[i] = c;
        i += 1;
    }
    table
}

static AAL5_CRC_TABLE: [u32; 256] = aal5_crc_table();

/// AAL5 CPCS CRC-32, non-reflected input and output.
/// The input must hold n bytes.
#[no_mangle]
pub unsafe extern "C" fn oa_aal5_crc32(n: usize, input: *const u8) -> u32 {
    let mut crc = !0u32;
    for &byte in slice::from_raw_parts(input, n) {
        crc = (crc << 8) ^ AAL5_CRC_TABLE[((crc >> 24) as u8 ^ byte) as usize];
    }
    !crc
}
