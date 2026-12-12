// Exact elliptic-curve trace by resolving the Hasse interval against
// independently chosen points on the curve and its quadratic twist.
// All field operations have the same meaning in one lane and eight lanes.
#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <stdexcept>
#include <string>
#include <vector>
#ifdef __AVX512IFMA__
#include <immintrin.h>
#endif

namespace eight {

using u64 = std::uint64_t;
using i64 = std::int64_t;
using u128 = __uint128_t;
using i128 = __int128_t;

constexpr u64 limit = u64{1} << 36;

inline u64 isqrt(u64 n) {
    u64 r = std::sqrt(static_cast<double>(n));
    while (r * r > n) --r;
    while ((r + 1) * (r + 1) <= n) ++r;
    return r;
}

struct Input {
    u64 p, a, b;
};

inline u64 modmul(u64 x, u64 y, u64 p) { return u128(x) * y % p; }

// For r=x^3+ax+b nonzero, Q=(rx,r^2) lies on the twist with
// A=r^2 a, B=r^3 b. Its trace is chi(r) times the desired trace.
// No square root extraction or choice of a particular square root is needed.
struct Probe {
    u64 p, a, x, y, r;
    explicit Probe(Input curve, u64 attempt = 0) {
        p = curve.p;
        u64 u = 0x9e3779b97f4a7c15ULL * (p ^ (attempt << 40));
        u ^= u >> 33;
        u %= p;
        // At most three roots in this prime field.
        for (;;) {
            r = (modmul(modmul(u, u, p) + curve.a, u, p) + curve.b) % p;
            if (r) break;
            u = (u + 1) % p;
        }
        y = modmul(r, r, p);
        x = modmul(u, r, p);
        a = modmul(curve.a, y, p);
    }
    Probe() = default;
};

struct Witnesses {
    // For a small order there may be several possible traces. Dropping an
    // entire uninformative probe keeps that ambiguity explicit.
    std::array<int32_t, 32> candidates;
    unsigned count = 0;
    bool usable = true;

    void add(int32_t t) {
        if (count == candidates.size()) { usable = false; return; }
        candidates[count++] = t;
    }
    void intersect(const Witnesses& other) {
        if (!other.usable) return;
        if (!usable) { *this = other; return; }
        unsigned written = 0;
        for (unsigned i = 0; i < count; ++i)
            for (unsigned j = 0; j < other.count; ++j)
                if (candidates[i] == other.candidates[j]) {
                    candidates[written++] = candidates[i];
                    break;
                }
        count = written;
    }
};

inline u64 inverse_neg(u64 n) {
    u64 t = 1;
    for (int i = 0; i < 6; ++i) t *= 2 - n * t;
    return 0 - t;
}

struct Scalar {
    using V = u64;
    static constexpr int lanes = 1;
    static constexpr int shift = 64;
    static V mask_eq(V a, V b) { return V(0) - (a == b); }
    static V mask_ge(V a, V b) { return V(0) - (a >= b); }
    static bool any(V x) { return x != 0; }
    static V mul(V x, V y, V p, V n) {
        const u128 z = u128(x) * y;
        const V m = V(z) * n;
        const V q = (z + u128(m) * p) >> 64;
        return q - (p & mask_ge(q, p));
    }
};

#ifdef __AVX512IFMA__
struct Ifma {
    using V = u64 __attribute__((vector_size(64)));
    static constexpr int lanes = 8;
    static constexpr int shift = 52;
    static V mask_eq(V a, V b) { return (V)(a == b); }
    static V mask_ge(V a, V b) { return (V)(a >= b); }
    static bool any(V x) { return _mm512_test_epi64_mask((__m512i)x, (__m512i)x); }
    static V mul(V x, V y, V p, V n) {
        const __m512i zero = _mm512_setzero_si512();
        // R=2^52. Since mp cancels xy modulo R, the carry into limb 1
        // is exactly one when the low limb of xy is nonzero.
        const __m512i lo = _mm512_madd52lo_epu64(zero, (__m512i)x, (__m512i)y);
        const __m512i m = _mm512_madd52lo_epu64(zero, lo, (__m512i)n);
        __m512i hi = _mm512_madd52hi_epu64(zero, (__m512i)x, (__m512i)y);
        hi = _mm512_madd52hi_epu64(hi, m, (__m512i)p);
        hi = _mm512_mask_add_epi64(hi, _mm512_test_epi64_mask(lo, lo), hi, _mm512_set1_epi64(1));
        return (V)_mm512_mask_sub_epi64(hi, _mm512_cmpge_epu64_mask(hi, (__m512i)p), hi, (__m512i)p);
    }
};
#endif

template<class F>
struct Hasse {
    using V = typename F::V;
    static constexpr int L = F::lanes;
    static constexpr int max_steps = 1500;
    using Row = std::array<u64, L>;
    struct Point { V x, y, z; };
    V p, inv, one, a;
    Point q;

    static V vector(const Row& values) {
        V bits;
        std::memcpy(&bits, values.data(), sizeof(V));
        return bits;
    }
    static Row unpack(V bits) {
        Row values;
        std::memcpy(values.data(), &bits, sizeof(V));
        return values;
    }
    static V choose(V mask, V x, V y) { return (mask & x) | (~mask & y); }
    static Point choose(V mask, Point x, Point y) {
        return {choose(mask, x.x, y.x), choose(mask, x.y, y.y), choose(mask, x.z, y.z)};
    }
    static V zero_mask(V x) { return F::mask_eq(x, V{}); }
    V add(V x, V y) const {
        const V z = x + y;
        return z - (p & F::mask_ge(z, p));
    }
    V sub(V x, V y) const { return x - y + (p & ~F::mask_ge(x, y)); }
    V mul(V x, V y) const { return F::mul(x, y, p, inv); }
    V sq(V x) const { return mul(x, x); }
    V twice(V x) const { return add(x, x); }
    V power(V x, V exponent, int bits) const {
        V y = one;
        for (int i = bits - 1; i >= 0; --i) {
            y = sq(y);
            y = choose(zero_mask((exponent >> i) & 1), y, mul(y, x));
        }
        return y;
    }
    Point dbl(Point r) const {
        const V xx = sq(r.x);
        const V yy = sq(r.y);
        const V s = twice(twice(mul(r.x, yy)));
        const V m = add(add(twice(xx), xx), mul(a, sq(sq(r.z))));
        const V nx = sub(sq(m), twice(s));
        return {nx, sub(mul(m, sub(s, nx)), twice(twice(twice(sq(yy))))), twice(mul(r.y, r.z))};
    }
    // Jacobian coordinates, including opposite points, repeated points
    // and infinity. The constant second summand can be affine (Q).
    template<bool affine = false>
    Point plus(Point r, Point s) const {
        V rz = sq(r.z), sz = affine ? one : sq(s.z);
        V u = affine ? r.x : mul(r.x, sz);
        V v = affine ? r.y : mul(r.y, mul(sz, s.z));
        V h = sub(mul(s.x, rz), u);
        V t = sub(mul(s.y, mul(rz, r.z)), v);
        V hh = sq(h), hhh = mul(hh, h), w = mul(u, hh);
        V x = sub(sub(sq(t), hhh), twice(w));
        Point out{x, sub(mul(t, sub(w, x)), mul(v, hhh)), mul(h, affine ? r.z : mul(r.z, s.z))};
        V same = zero_mask(h | t);
        if (F::any(same)) out = choose(same, dbl(r), out);
        out = choose(zero_mask(r.z), s, out);
        if constexpr (!affine) out = choose(zero_mask(s.z), r, out);
        return out;
    }
    Point times(V n, int bits) const {
        Point out{};
        for (int i = bits - 1; i >= 0; --i) {
            out = dbl(out);
            out = choose(zero_mask((n >> i) & 1), out, plus<true>(out, q));
        }
        return out;
    }
    // Every N in [p+1-H,p+1+H] belongs to one disjoint window
    // [C_j-m,C_j+m]. NQ=0 iff C_j Q = +/- i Q (0 <= i <= m).
    // The final partial window is trimmed back to the Hasse interval.
    void resolve(const Probe *in, Witnesses *out) {
        Row p0, i0, one0, a0, x0, y0, r0, h, center;
        u64 max_h = 0;
        int bits = 0;
        for (int k = 0; k < L; ++k) {
            u64 pk = in[k].p;
            p0[k] = pk;
            bits = std::max(bits, 64 - __builtin_clzll(pk));
            i0[k] = inverse_neg(pk);
            auto encode = [&](u64 n) -> u64 { return (u128(n) << F::shift) % pk; };
            one0[k] = encode(1);
            a0[k] = encode(in[k].a);
            x0[k] = encode(in[k].x);
            y0[k] = encode(in[k].y);
            r0[k] = encode(in[k].r);
            h[k] = isqrt(4 * pk);
            max_h = std::max(max_h, h[k]);
        }
        p = vector(p0); inv = vector(i0); one = vector(one0); a = vector(a0);
        q = {vector(x0), vector(y0), one};
        const Row chi = unpack(power(vector(r0), (p - 1) >> 1, bits));
        const int m = isqrt(max_h) + 1;
        const int step = 2 * m + 1;
        const int giants = int((2 * max_h) / step) + 1;
        const int count = m + giants;
        if (count > max_steps) throw std::logic_error("unsupported Hasse interval");
        for (int k = 0; k < L; ++k) center[k] = p0[k] + 1 - h[k] + m;
        struct Scratch { Point points[max_steps]; V prefix[max_steps]; };
        static thread_local Scratch work;
        Point *points = work.points;
        points[0] = q;
        for (int j = 1; j < m; ++j) points[j] = plus<true>(points[j-1], q);
        const Point stride = plus<true>(dbl(points[m-1]), q);
        points[m] = times(vector(center), bits + 1);
        for (int j = m + 1; j < count; ++j) points[j] = plus(points[j-1], stride);

        // One inversion per lane for every baby and giant X,Y together.
        V product = one;
        for (int j = 0; j < count; ++j) {
            work.prefix[j] = product;
            V z = points[j].z;
            product = mul(product, choose(zero_mask(z), one, z));
        }
        product = power(product, p - 2, bits);
        for (int j = count - 1; j >= 0; --j) {
            Point& t = points[j];
            V inverse = mul(product, work.prefix[j]);
            product = mul(product, choose(zero_mask(t.z), one, t.z));
            V z2 = sq(inverse);
            t.x = mul(t.x, z2);
            t.y = mul(t.y, mul(z2, inverse));
        }
        // Low-order baby collisions discard the entire probe. They can
        // never turn an ambiguous trace into a singleton.
        for (int k = 0; k < L; ++k) {
            u64 pk = p0[k];
            if (chi[k] != one0[k] && chi[k] != pk - one0[k])
                throw std::runtime_error("Euler criterion failed");
            const int sign = chi[k] == one0[k] ? 1 : -1;
            int16_t hash[2048]{};
            int mask = 15;
            while (mask < 2 * m) mask = mask * 2 + 1;
            auto slot = [&](u64 x) {
                int i = int(x & mask);
                while (hash[i] && unpack(points[hash[i] - 1].x)[k] != x)
                    i = (i + 1) & mask;
                return i;
            };
            Witnesses& w = out[k];
            for (int j = 0; j < m; ++j) {
                const Point &t = points[j];
                int i = slot(unpack(t.x)[k]);
                if (!unpack(t.z)[k] || !unpack(t.y)[k] || hash[i]) {
                    w.usable = false;
                    break;
                }
                hash[i] = j + 1;
            }
            if (!w.usable) continue;
            for (int j = 0; j < giants; ++j) {
                const Point &t = points[m+j];
                i64 n = center[k] + j * step;
                if (unpack(t.z)[k]) {
                    int i = hash[slot(unpack(t.x)[k])];
                    if (!i) continue;
                    const u64 baby = unpack(points[i-1].y)[k];
                    const u64 giant = unpack(t.y)[k];
                    if (giant == baby) n -= i;
                    else if (giant == pk - baby) n += i;
                    else throw std::runtime_error("matched X has inconsistent Y");
                }
                const i64 trace = sign * (i64(pk) + 1 - n);
                if (std::abs(trace) <= i64(h[k])) w.add(int32_t(trace));
            }
            if (w.count == 0) throw std::runtime_error("empty Hasse intersection at " + std::to_string(pk));
        }
    }
};

inline int32_t direct_trace(Input x) {
    // Used for tiny characteristics >3 and as an exact fallback when a
    // sequence of point probes fails to identify a unique trace.
    const u64 p = x.p;
    if (p > (u64{1} << 24)) throw std::runtime_error("unresolved Hasse interval at " + std::to_string(p));
    std::vector<int8_t> chi(p, -1);
    chi[0] = 0;
    for (u64 i = 1; i <= p / 2; ++i) chi[(i * i) % p] = 1;
    int trace = 0;
    for (u64 i = 0; i < p; ++i) trace -= chi[((i * i % p + x.a) * i + x.b) % p];
    return trace;
}

inline int32_t finish(Input x, Witnesses w, u64& retries) {
    for (u64 k = 1; k <= 24 && (!w.usable || w.count > 1); ++k) {
        ++retries;
        Probe point(x, k);
        Witnesses extra;
        Hasse<Scalar>{}.resolve(&point, &extra);
        w.intersect(extra);
        if (w.usable && w.count == 0)
            throw std::runtime_error("conflicting exact probes at " + std::to_string(x.p));
    }
    return w.usable && w.count == 1 ? w.candidates[0] : direct_trace(x);
}

void resolve_ifma(const Input* in, int32_t* result, u64& retries);

inline int32_t resolve_scalar(Input x, u64& retries) {
    if (x.p < 1024) return direct_trace(x);
    Probe point(x);
    Witnesses w;
    Hasse<Scalar>{}.resolve(&point, &w);
    return finish(x, w, retries);
}

}  // namespace eight
