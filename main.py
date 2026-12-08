#!/usr/bin/env python3
"""Exact 0/1 knapsack solver for make.fun's "0/1 Knapsack Blitz".

Reads a batch of cases from /input/<id>.in and writes one answer line per
case to /output/<id>.out.  Pure standard library, deterministic, no network.

Method, chosen per case by estimated cost (every case meets at least one of
the four bounds the rules guarantee):
  * all usable items fit  -> their total value (a sum);
  * otherwise a SWAR packed big-int DP over capacities (n * W small), or
    a SWAR packed big-int DP over values (n * total value small), or
    meet in the middle (n <= 30).
The packed DP stores one lane per capacity (or value) inside a single
Python int; each item is a shift, an add and a per-lane max/min done with a
guard bit per lane, so the whole DP step runs in C at big-int speed.
"""

import os
import sys


# ---------------------------------------------------------------------------
# SWAR packed DP over capacities: dp[c] = max value with weight exactly <= c.
# Lane width k bits (top bit is the guard, values use the low k-1 bits).
# ---------------------------------------------------------------------------
def _cap_dp(items, W, total_value, max_v):
    lanes = W + 1
    # Lane must hold dp + v without touching its guard bit.
    k = (total_value + max_v).bit_length() + 1
    # repunit: a 1 bit at the bottom of every lane.
    rep = ((1 << (k * lanes)) - 1) // ((1 << k) - 1)
    guard = rep << (k - 1)            # guard bit of every lane
    allbits = (1 << (k * lanes)) - 1  # every lane bit
    shift = k - 1
    dp = 0
    for w, v in items:
        # s[c] = dp[c - w] + v for c >= w, 0 below lane w (max() then keeps
        # dp there, since every dp lane is >= 0).  Adding v to every lane
        # first and shifting once is one big-int op cheaper than shifting
        # dp and the addend separately.
        s = (dp + v * rep) << (w * k)
        # Per-lane max(dp, s): t's guard bit is set exactly where dp >= s,
        # because adding the guard bit absorbs the borrow inside each lane.
        # The spread mask needs only the low k-1 bits of each lane: both
        # operands have a 0 guard bit, so the result's guard bit is 0
        # whichever side is picked.
        t = (dp | guard) - s
        m = t & guard
        m = m - (m >> shift)
        dp = (dp & m) | (s & (allbits ^ m))
    return dp >> (W * k)


# ---------------------------------------------------------------------------
# SWAR packed DP over values: dp[v] = min weight achieving exactly value v.
# ---------------------------------------------------------------------------
def _val_dp(items, W, total_weight, max_w):
    total_value = 0
    for _, v in items:
        total_value += v
    lanes = total_value + 1
    # Lane must hold INF + max_w without touching its guard bit.
    k = (total_weight + max_w + 1).bit_length() + 1
    rep = ((1 << (k * lanes)) - 1) // ((1 << k) - 1)
    guard = rep << (k - 1)
    allbits = (1 << (k * lanes)) - 1
    shift = k - 1
    inf = total_weight + 1
    dp = inf * rep - inf  # lane 0 = 0, every other lane = INF
    for w, v in items:
        # s[v'] = dp[v' - v] + w for v' >= v, 0 below lane v.  The min()
        # must keep dp below lane v, so force the selector mask there.
        vk = v * k
        s = (dp + w * rep) << vk
        lowmask = (1 << vk) - 1
        # Per-lane min(dp, s): t's guard bit is set exactly where s >= dp.
        # The spread mask needs only the low k-1 bits (both operands have a
        # 0 guard bit); lowmask forces dp below lane v, where s is 0.
        t = (s | guard) - dp
        m = t & guard
        m = (m - (m >> shift)) | lowmask
        dp = (dp & m) | (s & (allbits ^ m))
    # Max v whose lane holds a weight <= W.  Read lanes straight from the
    # little-endian bytes of the packed int, top value downwards.
    nbytes = (k * lanes + 7) // 8
    raw = dp.to_bytes(nbytes, "little")
    lane_mask = (1 << k) - 1
    chunk_len = (k + 7) // 8 + 1
    for v in range(total_value, -1, -1):
        bit = v * k
        byte_i = bit >> 3
        lane = (int.from_bytes(raw[byte_i:byte_i + chunk_len], "little")
                >> (bit & 7)) & lane_mask
        if lane <= W:
            return v
    return 0


# ---------------------------------------------------------------------------
# Meet in the middle: split, enumerate each half's subsets (weight <= W),
# prune to the Pareto frontier, combine with a two-pointer sweep.
# ---------------------------------------------------------------------------
def _mitm(items, W):
    half = len(items) // 2
    left = items[:half]
    right = items[half:]

    def frontier(part):
        # Subset sums, kept sorted by weight and pruned to the Pareto
        # frontier after every item: both halves stay sorted, so merging
        # the old list with the shifted one is linear and no big sort is
        # ever needed.  Equal weights keep the higher value (strictly
        # increasing values along the merged order).
        pairs = [(0, 0)]
        for w, v in part:
            new = [(pw + w, pv + v) for pw, pv in pairs if pw + w <= W]
            merged = []
            i = j = 0
            lp, ln = len(pairs), len(new)
            best = -1
            while i < lp or j < ln:
                if j >= ln or (i < lp and pairs[i][0] <= new[j][0]):
                    pw, pv = pairs[i]
                    i += 1
                else:
                    pw, pv = new[j]
                    j += 1
                if pv > best:
                    best = pv
                    merged.append((pw, pv))
            pairs = merged
        return [p[0] for p in pairs], [p[1] for p in pairs]

    lw, lv = frontier(left)
    rw, rv = frontier(right)
    ans = 0
    j = len(rw) - 1
    for i in range(len(lw)):
        rem = W - lw[i]
        while j >= 0 and rw[j] > rem:
            j -= 1
        if j < 0:
            break
        s = lv[i] + rv[j]
        if s > ans:
            ans = s
    return ans


# ---------------------------------------------------------------------------
# Pareto frontier (last-resort fallback): keep the list of (weight, value)
# pairs no other pair beats.  Always correct; used only when no bound the
# rules guarantee makes a packed DP or meet-in-the-middle cheap.
# ---------------------------------------------------------------------------
def _pareto(items, W):
    pairs = [(0, 0)]
    for w, v in items:
        pairs += [(pw + w, pv + v) for pw, pv in pairs if pw + w <= W]
        pairs.sort()
        out = []
        best = -1
        for pw, pv in pairs:
            if pv > best:
                best = pv
                out.append((pw, pv))
        pairs = out
    return pairs[-1][1] if pairs else 0


# ---------------------------------------------------------------------------
# One case: filter, shortcut, then the cheapest exact method.
# ---------------------------------------------------------------------------
def _solve_case(flat, start, count, W):
    end = start + 2 * count
    if count:
        # Fast all-fit check on C-speed slice sums: if the total weight of
        # every item is within W, each item is usable and the answer is the
        # total value (zero-value items add nothing).
        if sum(flat[start:end:2]) <= W:
            return sum(flat[start + 1:end:2])
    usable = []
    total_w = 0
    total_v = 0
    max_w = 0
    max_v = 0
    for i in range(start, end, 2):
        w = flat[i]
        v = flat[i + 1]
        if w <= W and v > 0:
            usable.append((w, v))
            total_w += w
            total_v += v
            if w > max_w:
                max_w = w
            if v > max_v:
                max_v = v
    n = len(usable)
    if n == 0:
        return 0
    if total_w <= W:
        return total_v
    if n == 1:
        return usable[0][1]
    # Dominance cut: among items of equal weight only the floor(W / w)
    # highest-value ones can ever be taken together, so the rest can never
    # appear in an optimal set.  Apply it only when it at least halves n,
    # so the sort never costs more than it saves.
    if n > 64:
        counts = {}
        for w, _ in usable:
            counts[w] = counts.get(w, 0) + 1
        reduced = 0
        for w, c in counts.items():
            k = W // w
            reduced += c if c < k else k
        if reduced * 2 < n:
            by_w = {}
            for w, v in usable:
                by_w.setdefault(w, []).append(v)
            usable = []
            total_w = 0
            total_v = 0
            max_w = 0
            for w, vs in by_w.items():
                vs.sort(reverse=True)
                for v in vs[:W // w]:
                    usable.append((w, v))
                    total_w += w
                    total_v += v
                    if w > max_w:
                        max_w = w
            n = len(usable)
    cap_cost = n * (W + 1)
    val_cost = n * (total_v + 1)
    mitm_cost = ((1 << (n // 2)) + (1 << (n - n // 2))) * 6
    best = min(cap_cost, val_cost, mitm_cost)
    if best > 20000000:
        # No bound makes a packed DP or MITM cheap (the rules say this
        # cannot happen); fall back to the Pareto frontier, never crash.
        return _pareto(usable, W)
    if best == cap_cost:
        return _cap_dp(usable, W, total_v, max_v)
    if best == val_cost:
        return _val_dp(usable, W, total_w, max_w)
    return _mitm(usable, W)


def solve(data):
    nums = list(map(int, data.split()))
    if not nums:
        return ""
    t = nums[0]
    idx = 1
    out = []
    for _ in range(t):
        n = nums[idx]
        W = nums[idx + 1]
        idx += 2
        out.append(str(_solve_case(nums, idx, n, W)))
        idx += 2 * n
    return "\n".join(out) + "\n"


def main():
    if os.path.isdir("/input"):
        names = sorted(os.listdir("/input"))
    else:
        names = []
    if names:
        in_path = os.path.join("/input", names[0])
        stem = names[0][:-3] if names[0].endswith(".in") else names[0]
        os.makedirs("/output", exist_ok=True)
        out_path = os.path.join("/output", stem + ".out")
        with open(in_path, "rb") as f:
            data = f.read()
        result = solve(data)
        with open(out_path, "w") as f:
            f.write(result)
    elif len(sys.argv) > 1:
        with open(sys.argv[1], "rb") as f:
            data = f.read()
        result = solve(data)
        if len(sys.argv) > 2:
            with open(sys.argv[2], "w") as f:
                f.write(result)
        else:
            sys.stdout.write(result)
    else:
        sys.stdout.write(solve(sys.stdin.buffer.read()))


if __name__ == "__main__":
    main()
