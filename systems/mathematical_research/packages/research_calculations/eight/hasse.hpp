// Exact elliptic-curve trace by resolving the Hasse interval against
// independently chosen points on the curve and its quadratic twist.
// All field operations have the same meaning in one lane and eight lanes.
#pragma once

#include <algorithm>
#include <array>
#include <bit>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <stdexcept>
#include <string>
#include <vector>
#include "order_three.hpp"
#include "order_four.hpp"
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
    static u64 montgomery_factor(u64 p) { return inverse_neg(p); }
    static V mask_eq(V a, V b) { return V(0) - (a == b); }
    static V mask_ge(V a, V b) { return V(0) - (a >= b); }
    static bool any(V x) { return x != 0; }
    static V add(V x, V y, V p) {
        const V z = x + y;
        return z - (p & mask_ge(z, p));
    }
    static V sub(V x, V y, V p) { return x - y + (p & ~mask_ge(x, y)); }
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
    static u64 montgomery_factor(u64 p) { return 0 - inverse_neg(p); }
    static V mask_eq(V a, V b) { return (V)(a == b); }
    static bool any(V x) { return _mm512_test_epi64_mask((__m512i)x, (__m512i)x); }
    // Both inputs are canonical and p < 2^36. A subtraction below zero
    // wraps to a large unsigned value, so min selects the canonical result.
    static V min_unsigned(V x, V y) {
        return (V)_mm512_maskz_min_epu64(0xff, (__m512i)x, (__m512i)y);
    }
    static V add(V x, V y, V p) { return min_unsigned(x+y, x+y-p); }
    static V sub(V x, V y, V p) { return min_unsigned(x-y, x-y+p); }
    template<bool loose = false>
    static V mul(V x, V y, V p, V n) {
        const __m512i zero = _mm512_setzero_si512();
        // R=2^52, n=p^-1 mod R. Then m=xy*n mod R gives *equal*
        // low limbs in xy and mp. The high-limb difference is exactly
        // (xy-mp)/R, even when the low limb vanishes. Both high limbs
        // are below p, so the same modular subtraction works here.
        const __m512i lo = _mm512_madd52lo_epu64(zero, (__m512i)x, (__m512i)y);
        const __m512i m = _mm512_madd52lo_epu64(zero, lo, (__m512i)n);
        // For another product, accumulate p in the high limb. This
        // leaves a positive representative below 2p, including p for 0.
        const V xy = (V)_mm512_madd52hi_epu64(loose ? (__m512i)p : zero, (__m512i)x, (__m512i)y);
        const V mp = (V)_mm512_madd52hi_epu64(zero, m, (__m512i)p);
        if constexpr (loose) return xy-mp;
        return sub(xy, mp, p);
    }
};
#endif

template<class F>
struct Hasse {
    using V = typename F::V;
    static constexpr int L = F::lanes;
    static constexpr int max_steps = 1500;
    // Keep alignment part of the row type, including returned rows.
    // GCC 13's ASan fake stack can otherwise give an inlined vector
    // spill only 32-byte alignment even with a storeu intrinsic.
    struct alignas(V) Row : std::array<u64,L> {};
    static_assert(sizeof(Row) == sizeof(V));
    struct Point { V x, y, z; };
    struct Scratch { Point points[max_steps]; V prefix[max_steps]; };
    V p, inv, one, a;
    Point q;

    static V vector(const Row& values) { return std::bit_cast<V>(values); }
    static Row unpack(V bits) { return std::bit_cast<Row>(bits); }
    static V choose(V mask, V x, V y) { return (mask & x) | (~mask & y); }
    static Point choose(V mask, Point x, Point y) {
        return {choose(mask, x.x, y.x), choose(mask, x.y, y.y), choose(mask, x.z, y.z)};
    }
    static V zero_mask(V x) { return F::mask_eq(x, V{}); }
    static bool any(V x) { return F::any(x); }
    V add(V x, V y) const { return F::add(x, y, p); }
    V sub(V x, V y) const { return F::sub(x, y, p); }
    // In this search even the ladder's loose inputs are below 18p.
    // For p < 2^36 this gives xy < Rp with R = 2^52 or 2^64.
    V mul(V x, V y) const { return F::mul(x, y, p, inv); }
    V loose_mul(V x, V y) const {
        if constexpr (L == 1) return mul(x,y);
        else return F::template mul<true>(x,y,p,inv);
    }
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
    // Compute [n]Q from the consecutive projective abscissae of
    // [n]Q and [n+1]Q. No division by x(Q), which may be zero.
    // First giant anchor only. Derivation in the repository's hasse.md.
    Point center_point(V n, int bits) const {
        const V b = sub(sq(q.y),mul(q.x,add(sq(q.x),a)));
        V x = one, z{}, u = q.x, v = one;
        auto exchange = [&](V bit) {
            const V mask = zero_mask(bit);
            const V saved_x = x, saved_z = z;
            x = choose(mask,x,u);
            z = choose(mask,z,v);
            u = choose(mask,u,saved_x);
            v = choose(mask,v,saved_z);
        };
        const V changes = n^(n>>1);
        const V bound = L == 1 ? p : p+p;
        for (int i=bits-1; i>=0; --i) {
            exchange((changes>>i)&1);
            const V xx = loose_mul(x,x), xz = loose_mul(x,z), zz = loose_mul(z,z);
            const V azz = loose_mul(a,zz), bzz = loose_mul(b,zz);
            const V xu = loose_mul(x,u), xv = loose_mul(x,v);
            const V zu = loose_mul(z,u), zv = loose_mul(z,v);
            const V sum = loose_mul(xu+loose_mul(a,zv),xv+zu);
            const V delta = xv+bound-zu, diff = xx+bound-azz;
            const V denom = loose_mul(delta,delta);
            u = 2*sum+4*loose_mul(loose_mul(b,zv),zv)+bound-loose_mul(q.x,denom);
            v = denom;
            x = loose_mul(diff,diff)+8*(bound-loose_mul(bzz,xz));
            z = 4*(loose_mul(xz,xx+azz)+loose_mul(bzz,zz));
        }
        exchange(n&1);
        x = mul(x,one);
        z = mul(z,one);
        u = mul(u,one);
        v = mul(v,one);
        // With the neighboring abscissa U/V, recover the ordinate
        // of [n]Q at Jacobian denominator 2*y(Q)*Z*V.
        const V qz = mul(q.x,z), y2 = twice(q.y);
        const V first = mul(add(mul(x,q.x),mul(a,z)),add(x,qz));
        const V second = twice(mul(b,sq(z)));
        const V numerator = sub(mul(add(first,second),v),mul(u,sq(sub(x,qz))));
        const V jz = mul(mul(y2,z),v), factor = mul(jz,mul(y2,v));
        const Point result{mul(x,factor),mul(numerator,factor),jz};
        // Neighbor at infinity implies -Q. A current infinity retains
        // zero Z for the existing complete Jacobian fallback.
        return choose(zero_mask(v),Point{q.x,sub(V{},q.y),one},result);
    }

    // Add a fixed point sharing the current Jacobian denominator.
    // Return the sum and re-express the fixed point at the new scale.
    // Equal abscissae zero Z. A caller must check all generated
    // denominators and use its complete fallback on a zero.
    Point advance(Point from, Point& step) const {
        const V h = sub(step.x,from.x);
        const V t = sub(step.y,from.y);
        const V hh = sq(h);
        const V u = mul(from.x,hh), v = mul(step.x,hh);
        const V w = mul(step.y,sub(v,u));
        const V x = sub(sub(sq(t),u),v);
        const V y = sub(mul(t,sub(v,x)),w);
        const V z = mul(from.z,h);
        step = {v,w,z};
        return {x,y,z};
    }

    // Fill the nonempty range with start, start+step, ... . Both
    // inputs retain their original values for the caller.
    template<int stride = 1>
    void chain(Point* dst, int count, Point start, Point step) const {
        dst[0] = start;
        if (count==1) return;
        const V common = mul(start.z,step.z);
        auto rescale = [&](Point t, V z) {
            const V z2 = sq(z);
            return Point{mul(t.x,z2),mul(t.y,mul(z,z2)),common};
        };
        Point current = rescale(start,step.z);
        step = rescale(step,start.z);
        for (int i=1; i<count; ++i) {
            current = advance(current,step);
            dst[i*stride] = current;
        }
    }

    // Invert a power-of-two number of column products with a balanced
    // tree. A zero anywhere defers the batch to jacobian_table().
    template<int n>
    bool invert_columns(V* values, int bits) const {
        static_assert(n>0 && !(n&(n-1)));
        if constexpr (n==1) {
            V x = values[0], result = x;
            if (F::any(zero_mask(x) | zero_mask(x^p))) return false;
            // p-2 is odd. Square independently of the accumulator.
            for (int i=1; i<bits; ++i) {
                x = loose_mul(x,x);
                result = choose(zero_mask(((p-2)>>i)&1),result,loose_mul(result,x));
            }
            values[0] = result;
        } else {
            V pairs[n/2];
            for (int i=0; i<n/2; ++i) pairs[i] = loose_mul(values[i],values[i+n/2]);
            if (!invert_columns<n/2>(pairs,bits)) return false;
            for (int i=0; i<n/2; ++i) {
                const V right = loose_mul(values[i],pairs[i]);
                values[i] = loose_mul(values[i+n/2],pairs[i]);
                values[i+n/2] = right;
            }
        }
        return true;
    }

    // Keep the complete Jacobian recurrence for short tables, exceptional
    // points, and exact differential checks of the accelerated generation.
    void jacobian_table(Scratch& work, int m, int count, V center, int bits) const {
        Point *points = work.points;
        points[0] = q;
        for (int j = 1; j < m; ++j) points[j] = plus<true>(points[j-1], q);
        const Point stride = plus<true>(dbl(points[m-1]), q);
        points[m] = times(center, bits + 1);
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
    }

    // Each row stores A-wD, ..., A, ..., A+wD. The two points A+iD and
    // A-iD share one denominator X(A)-X(iD). In the vector table store
    // their slopes and canonical X coordinates, evaluating Y on demand.
    // The scalar path keeps complete affine points. Only offsets and
    // row centers need projective recurrences.
    static constexpr int w = 16, width = 2*w+1;
    template<int spacing = 1>
    bool paired_table(Scratch& work, int m, int giants, V center, int bits,
                      int& giant_start) const {
        static_assert(spacing == 1 || spacing == 4 || spacing == 12);
        if (m < width+w) return false;
        const int babies = (m-w+width-1)/width;
        const int rows = babies + (giants+width-1)/width;
        // Store the two offset tables at the ends of scratch. Pad the
        // final row of each sequence. Only m and giants points are read.
        if (2*w + rows*width > max_steps) return false;
        Point *offset[2] = {work.points, work.points + max_steps-w};
        auto anchor = [&](int j) -> Point& { return work.points[2*w + j*width]; };
        Point* seeds[2*w + max_steps/width];
        int count = 0;
        // Baby steps use D=[spacing]Q. Centers are still multiples of
        // the original Q and need not be in the subgroup generated by D.
        Point unit = q;
        if constexpr (spacing == 4) unit = dbl(dbl(q));
        if constexpr (spacing == 12) unit = dbl(dbl(plus<true>(dbl(q),q)));
        for (int side = 0; side < 2; ++side) {
            Point *d = offset[side];
            if (side == 0) {
                d[0] = unit;
            } else {
                // Recover mD from its own row, before switching to the
                // giant increment S=(2m+1)D.
                const int j = (m-w-1)/width;
                const int delta = m - (j+1)*width;
                Point last = anchor(j);
                if (delta) {
                    Point b = offset[0][std::abs(delta)-1];
                    if (delta < 0) b.y = sub(V{}, b.y);
                    last = plus(last, b);
                }
                d[0] = plus<spacing==1>(dbl(last), unit);
            }
            chain(d+1,w-1,dbl(d[0]),d[0]);
            for (int i = 0; i < w; ++i) seeds[count++] = &d[i];
            const Point step = side ? plus(dbl(d[w-1]), d[0]) : plus<spacing==1>(dbl(d[w-1]), unit);
            const int start = side ? babies : 0, end = side ? rows : babies;
            // Baby row centers are 33D, 66D, ... after the initial 1..16.
            // Giant row centers are C Q + (16 + 33j)S, starting with C Q
            // at the left edge. bits+1 covers the extra 16 strides here.
            if (side) {
                const Point first = center_point(center+u64(spacing*w*(2*m+1)),bits+1);
                chain<width>(&anchor(start),end-start,first,step);
            } else {
                anchor(start) = step;
                if (end > start+1)
                    chain<width>(&anchor(start+1),end-start-1,dbl(step),step);
            }
            for (int j = start; j < end; ++j) seeds[count++] = &anchor(j);
        }

        // Normalize the seeds with the same number of independent
        // product chains as the affine pairs. Every table has at least
        // w offsets. Zero factors retain the complete fallback.
        V column[w];
        for (int i=0; i<w; ++i) column[i] = seeds[i]->z;
        for (int i=w; i<count; ++i) {
            work.prefix[i] = column[i%w];
            column[i%w] = loose_mul(column[i%w],seeds[i]->z);
        }
        if (!invert_columns<w>(column,bits)) return false;
        auto normalize = [&](Point& t, V inverse) {
            const V z2 = loose_mul(inverse,inverse);
            t = {mul(t.x,z2),mul(t.y,loose_mul(z2,inverse)),one};
        };
        for (int i=count-1; i>=w; --i) {
            Point& t = *seeds[i];
            const V inverse = loose_mul(column[i%w],work.prefix[i]);
            column[i%w] = loose_mul(column[i%w],t.z);
            normalize(t,inverse);
        }
        for (int i=0; i<w; ++i) normalize(*seeds[i],column[i]);

        // The first row is always on the baby side. A vanishing slope
        // denominator is represented by p and rejected at the tree root.
        for (int i=0; i<w; ++i) column[i] = anchor(0).x+p-offset[0][i].x;
        for (int j=1; j<rows; ++j) {
            const Point *d = offset[j >= babies];
            V *before = work.prefix + w*j;
            const V xp = anchor(j).x+p;
            for (int i = 0; i < w; ++i) {
                before[i] = column[i];
                column[i] = loose_mul(column[i],xp-d[i].x);
            }
        }
        if (!invert_columns<w>(column,bits)) return false;
        // In reverse order, row j writes X at w+width*j and above.
        // All still-needed prefixes, including row j, end before that.
        if constexpr (L>1)
            for (int i=0; i<w; ++i) work.prefix[i] = offset[0][i].x;
        for (int j = rows-1; j >= 0; --j) {
            const Point *d = offset[j >= babies];
            const V *before = work.prefix + w*j;
            V *keys = work.prefix + 2*w + j*width;
            Point *a0 = &anchor(j);
            const V x = a0->x, y = a0->y;
            if constexpr (L>1) keys[0] = x;
            for (int i = 0; i < w; ++i) {
                V inverse = column[i];
                if (j) {
                    inverse = loose_mul(inverse,before[i]);
                    column[i] = loose_mul(column[i],x+p-d[i].x);
                }
                auto point = [&](int pos, V numerator) {
                    const V slope = loose_mul(numerator,inverse);
                    if constexpr (L>1) {
                        // The biased difference lies in [0,4p). Reduce
                        // it fully before equality tests and hashing.
                        const V t = loose_mul(slope,slope)+(2*p-x-d[i].x);
                        const V r = F::min_unsigned(t,t-2*p);
                        keys[pos] = F::min_unsigned(r,r-p);
                        a0[pos].y = slope;
                    } else {
                        const V nx = sub(sq(slope),add(x,d[i].x));
                        a0[pos] = {nx, sub(mul(slope, sub(x,nx)),y), one};
                    }
                };
                point(i+1,y+p-d[i].y);
                point(-i-1,y+d[i].y);
            }
        }
        giant_start = w + babies*width;
        return true;
    }

    static u64 lane(const V& value, int k) {
        if constexpr (L == 1) return value;
        else return value[k];
    }

    struct AffineLane {
        const Point *points;
        int k;
        u64 x(int i) const { return lane(points[i].x,k); }
        u64 y(int i) const { return lane(points[i].y,k); }
        bool finite(int i) const { return lane(points[i].z,k) != 0; }
    };
    struct SlopeLane {
        const Point *points;
        const V *keys;
        int k;
        u64 pk, factor;
        u64 x(int i) const { return lane(keys[i],k); }
        bool finite(int) const { return true; }
        u64 y(int i) const {
            static_assert(F::shift == 52);
            const u64 value = lane(points[i].y,k);
            // The initial offsets and every row center are already affine.
            if (i<w) return value;
            const int center = 2*w + ((i-w)/width)*width;
            if (center==i) return value;
            const Point& a0 = points[center];
            const u64 dx = lane(a0.x,k)+pk-x(i), ay = lane(a0.y,k);
            // Same Montgomery scale as the vector slope. Reduce in
            // this lane only, then return the canonical signed ordinate.
            const u128 z = u128(value)*dx;
            const u64 m = (u64(z)*factor) & ((u64{1}<<52)-1);
            const u64 t = pk + u64(z>>52) - u64((u128(m)*pk)>>52);
            const u64 r = t<pk ? t : t-pk;
            return r<ay ? r+pk-ay : r-ay;
        }
    };
    auto paired_lane(const Scratch& work, int k) const {
        if constexpr (L==1) return AffineLane{work.points,k};
        else return SlopeLane{work.points,work.prefix,k,lane(p,k),lane(inv,k)};
    }

    // Pass plain table pointers across this call boundary. Pulling the
    // thread-local scratch lookup and a copy of the whole vector into each
    // scalar probe is particularly expensive for the eight-prime path.
    template<bool paired = false, int spacing = 1, class Lane>
    [[gnu::noinline]] static void match_lane(Lane data, int m,
            int giant_start, int giants, u64 pk, u64 center, u64 h, int sign,
            Witnesses& out) {
        // Each bucket has a cheap negative test and a chain of all baby
        // indices in it. Equal X always sets the same bit in the same
        // bucket. A bit hit still needs an exact full-width comparison.
        struct Bucket { uint32_t tags, head; };
        Bucket table[1024];
        std::uint16_t next[max_steps];
        int mask = 15;
        while (mask < m && mask < 1023) mask = 2*mask+1;
        std::fill_n(table, mask+1, Bucket{});
        auto bit = [](u64 x) { return uint32_t{1} << (x & 31); };
        auto find = [&](const Bucket& bucket, u64 x) -> int {
            if (!(bucket.tags & bit(x))) return 0;
            int i = bucket.head;
            while (i && data.x(i-1) != x) i = next[i-1];
            return i;
        };
        for (int j = 0; j < m; ++j) {
            const u64 x = data.x(j);
            Bucket& bucket = table[(x >> 5) & mask];
            if (!paired && (!data.finite(j) || !data.y(j) || find(bucket, x))) {
                out.usable = false;
                return;
            }
            next[j] = bucket.head;
            bucket.head = j+1;
            bucket.tags |= bit(x);
        }
        if constexpr (paired) {
            // Every baby and giant is finite. For order d > m,
            // the baby check fails exactly when d <= 2m. At d=2m
            // the last Y vanishes. For d<2m, X_m repeats X_{d-m}.
            // next[m-1] skips the last baby in its own bucket.
            const u64 x = data.x(m-1);
            if (!data.y(m-1) || find({bit(x),next[m-1]},x)) {
                out.usable = false;
                return;
            }
        }
        const int step = spacing*(2*m+1);
        for (int j = 0; j < giants; ++j) {
            const int at = giant_start+j;
            i64 n = center + j*step;
            if (paired || data.finite(at)) {
                const u64 x = data.x(at);
                const int i = find(table[(x >> 5) & mask], x);
                if (!i) continue;
                const u64 baby = data.y(i-1), giant = data.y(at);
                if (giant == baby) n -= spacing*i;
                else if (giant == pk - baby) n += spacing*i;
                else throw std::runtime_error("matched X has inconsistent Y");
            }
            const i64 trace = sign * (i64(pk) + 1 - n);
            if (std::abs(trace) <= i64(h)) out.add(int32_t(trace));
        }
        if (out.count == 0) throw std::runtime_error("empty Hasse intersection at " + std::to_string(pk));
    }

    // Restrict candidate orders by a proven congruence on the probe
    // twist. Every eligible N belongs to exactly one complete or clipped
    // window. If the paired table is exceptional, search the full range.
    template<int spacing>
    bool reduced(Scratch& work, const Row& h, u64 max_h, int bits,
                 const Row& chi, Witnesses* out) const {
        static_assert(spacing == 4 || spacing == 12);
        const int m = isqrt(max_h / spacing) + 1;
        if (m < width+w) return false;
        const int giants = int((2*max_h)/(spacing*(2*m+1))) + 1;
        const Row mod = unpack(p), ones = unpack(one);
        Row residue = unpack(order_four(*this,bits));
        if constexpr (spacing == 12) {
            // 9 = (1,0) and 4 = (0,1) in Z/4 x Z/3.
            const Row three = unpack(order_three(*this,bits));
            for (int k=0; k<L; ++k) residue[k]=(9*residue[k]+4*three[k])%12;
        }
        Row center;
        for (int k=0; k<L; ++k) {
            const u64 low = mod[k]+1-h[k];
            const u64 skip = (residue[k]+spacing-low%spacing)%spacing;
            center[k] = low + skip + spacing*m;
        }
        int start;
        if (!paired_table<spacing>(work,m,giants,vector(center),bits,start)) return false;
        for (int k=0; k<L; ++k) {
            const int sign = chi[k] == ones[k] ? 1 : -1;
            match_lane<true,spacing>(paired_lane(work,k),m,start,giants,mod[k],center[k],h[k],sign,out[k]);
        }
        return true;
    }

    // Every N in [p+1-H,p+1+H] belongs to one disjoint window
    // [C_j-m,C_j+m]. NQ=0 iff C_j Q = +/- i Q (0 <= i <= m).
    // The final partial window is trimmed back to the Hasse interval.
    template<bool use_orders = false>
    bool resolve_impl(const Probe *in, Witnesses *out, bool allow_paired) {
        Row p0, i0, one0, a0, x0, y0, r0, h, center;
        u64 max_h = 0;
        int bits = 0;
        for (int k = 0; k < L; ++k) {
            u64 pk = in[k].p;
            p0[k] = pk;
            bits = std::max(bits, 64 - __builtin_clzll(pk));
            i0[k] = F::montgomery_factor(pk);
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
        for (int k=0; k<L; ++k)
            if (chi[k] != one0[k] && chi[k] != p0[k] - one0[k])
                throw std::runtime_error("Euler criterion failed");
        if constexpr (use_orders) {
            // At shorter widths the cost of the three-torsion
            // calculation outweighs its savings in table generation.
            if (allow_paired && (bits > 30
                    ? reduced<12>(scratch(),h,max_h,bits,chi,out)
                    : reduced<4>(scratch(),h,max_h,bits,chi,out))) return true;
        }
        const int m = isqrt(max_h) + 1;
        const int step = 2 * m + 1;
        const int giants = int((2 * max_h) / step) + 1;
        const int count = m + giants;
        if (count > max_steps) throw std::logic_error("unsupported Hasse interval");
        for (int k = 0; k < L; ++k) center[k] = p0[k] + 1 - h[k] + m;
        Scratch& work = scratch();
        Point *points = work.points;
        int giant_start = m;
        const bool paired = allow_paired && paired_table(work, m, giants, vector(center), bits, giant_start);
        if (!paired) jacobian_table(work, m, count, vector(center), bits);
        // Low-order baby collisions discard the entire probe. They can
        // never turn an ambiguous trace into a singleton.
        for (int k = 0; k < L; ++k) {
            u64 pk = p0[k];
            const int sign = chi[k] == one0[k] ? 1 : -1;
            if (allow_paired) {
                if (paired)
                    match_lane<true>(paired_lane(work,k),m,giant_start,giants,pk,center[k],h[k],sign,out[k]);
                else
                    match_lane(AffineLane{points,k},m,giant_start,giants,pk,center[k],h[k],sign,out[k]);
                continue;
            }
            // Independent open-addressing reference for the native
            // differential harness, including the exceptional-point cases.
            int16_t hash[2048]{};
            int mask = 15;
            while (mask < 2 * m) mask = mask * 2 + 1;
            auto slot = [&](u64 x) {
                int i = int(x & mask);
                while (hash[i] && lane(points[hash[i] - 1].x, k) != x)
                    i = (i + 1) & mask;
                return i;
            };
            Witnesses& w = out[k];
            for (int j = 0; j < m; ++j) {
                const Point &t = points[j];
                int i = slot(lane(t.x, k));
                if (!lane(t.z, k) || !lane(t.y, k) || hash[i]) {
                    w.usable = false;
                    break;
                }
                hash[i] = j + 1;
            }
            if (!w.usable) continue;
            for (int j = 0; j < giants; ++j) {
                const Point &t = points[giant_start+j];
                i64 n = center[k] + j * step;
                if (lane(t.z, k)) {
                    int i = hash[slot(lane(t.x, k))];
                    if (!i) continue;
                    const u64 baby = lane(points[i-1].y, k);
                    const u64 giant = lane(t.y, k);
                    if (giant == baby) n -= i;
                    else if (giant == pk - baby) n += i;
                    else throw std::runtime_error("matched X has inconsistent Y");
                }
                const i64 trace = sign * (i64(pk) + 1 - n);
                if (std::abs(trace) <= i64(h[k])) w.add(int32_t(trace));
            }
            if (w.count == 0) throw std::runtime_error("empty Hasse intersection at " + std::to_string(pk));
        }
        return paired;
    }
    static Scratch& scratch() {
        static thread_local Scratch work;
        return work;
    }
    void resolve(const Probe *in, Witnesses *out) {
        resolve_impl<true>(in, out, true);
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
