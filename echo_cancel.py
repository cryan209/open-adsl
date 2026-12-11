"""Hybrid echo and echo cancelling for the overlapped spectrum option.

G.992.1 separates the directions by FDM or by echo cancelling (10.1.2).
With the overlapped spectrum option (C-MSG1 / R-MSG1 bit 16, 10.6.4, 10.7.6)
the ATU-C sends downstream tones down to the lowest upstream tone, and
each receiver removes the echo of its own transmitter. C-ECT and R-ECT
(10.4.7, 10.5.4) are vendor-defined signals sent while the far end is
quiet or sends only its pilot, so the near end can train its canceller.

`Hybrid` is the bench's near-end echo path: a few (delay, gain) taps from
the ATU's own transmit samples into its own receiver, on the common
sample clock. `Canceller` fits an FIR of `length` taps to the echo by
least squares over a training window and subtracts its estimate from
every later read.
"""
import math

HISTORY = 1 << 15


class Hybrid:
    """Own transmit samples by absolute time, and the echo they make."""

    def __init__(self, taps=()):
        self.taps = tuple(taps)             # ((delay samples, gain), ...)
        self.start = 0                      # Absolute time of self.tx[0].
        self.tx = []

    def record(self, time, samples):
        end = self.start + len(self.tx)
        if time > end:
            self.tx.extend([0.0] * (time - end))
        elif time < end:
            raise ValueError("transmit samples out of order")
        self.tx.extend(samples)
        if len(self.tx) > 2 * HISTORY:
            drop = len(self.tx) - HISTORY
            del self.tx[:drop]
            self.start += drop

    def history(self, first, n):
        """Own transmit samples for absolute times first .. first + n - 1."""
        out = [0.0] * n
        lo, hi = max(first, self.start), min(first + n, self.start + len(self.tx))
        if lo < hi:
            out[lo - first:hi - first] = self.tx[lo - self.start:hi - self.start]
        return out

    def filtered(self, coefficients, start, n):
        """sum_j c_j x[t - j] for t in start .. start + n - 1."""
        span = max((d for d, _ in coefficients), default=0)
        x = self.history(start - span, n + span)
        out = [0.0] * n
        for d, c in coefficients:
            if c:
                offset = span - d
                out = [a + c * b for a, b in zip(out, x[offset:offset + n])]
        return out

    def add_echo(self, start, samples):
        if not self.taps:
            return samples
        echo = self.filtered(self.taps, start, len(samples))
        return [a + b for a, b in zip(samples, echo)]


class Canceller:
    """Least-squares FIR echo canceller over the near end's own transmit signal."""

    def __init__(self, length=24, ridge=1e-3):
        self.length = length
        # Tikhonov weight relative to the largest diagonal. The ATU-R can
        # only train over its own band (tones 7-31), where an unweighted fit
        # is ill-conditioned and amplifies its out-of-band leakage.
        self.ridge = ridge
        self.coefficients = None
        self.residual_db = None             # Window power after cancelling, re before (dB).

    @property
    def trained(self):
        return self.coefficients is not None

    def fit(self, hybrid, start, received):
        """Normal equations from the training window; the far end is quiet
        or sends tones the near-end signal does not correlate with."""
        L, n = self.length, len(received)
        x = hybrid.history(start - L + 1, n + L - 1)
        # Column j is x[t - j]: x[(L - 1 - j) + i] for row i.
        cols = [x[L - 1 - j:L - 1 - j + n] for j in range(L)]
        gram = [[0.0] * L for _ in range(L)]
        for i in range(L):
            for j in range(i, L):
                gram[i][j] = gram[j][i] = sum(a * b for a, b in zip(cols[i], cols[j]))
        rhs = [sum(a * b for a, b in zip(cols[j], received)) for j in range(L)]
        scale = max(gram[i][i] for i in range(L)) or 1.0
        for i in range(L):
            gram[i][i] += self.ridge * scale    # Keep the system well posed.
        h = _solve(gram, rhs)
        self.coefficients = tuple((j, c) for j, c in enumerate(h))
        estimate = hybrid.filtered(self.coefficients, start, n)
        before = sum(v * v for v in received)
        after = sum((v - e) ** 2 for v, e in zip(received, estimate))
        self.residual_db = 10 * math.log10(after / before) if before and after else None
        return self

    def cancel(self, hybrid, start, samples):
        if not self.trained:
            return samples
        estimate = hybrid.filtered(self.coefficients, start, len(samples))
        return [a - b for a, b in zip(samples, estimate)]


def _solve(a, b):
    """Gaussian elimination with partial pivoting."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        m[c], m[p] = m[p], m[c]
        if m[c][c] == 0:
            continue
        for r in range(c + 1, n):
            f = m[r][c] / m[c][c]
            if f:
                m[r] = [x - f * y for x, y in zip(m[r], m[c])]
    out = [0.0] * n
    for r in range(n - 1, -1, -1):
        s = m[r][n] - sum(m[r][k] * out[k] for k in range(r + 1, n))
        out[r] = s / m[r][r] if m[r][r] else 0.0
    return out
