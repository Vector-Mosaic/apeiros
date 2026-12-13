#include "native.hpp"
#include <bit>
#include <type_traits>
#if defined(__x86_64__) && defined(EIGHT_IFMA)
#include <immintrin.h>
#endif

using namespace eight;
static_assert(std::endian::native == std::endian::little);

namespace {

// Raw little-endian two's complement. Only the bin translation needs
// 192 bits. Unsigned limb operations implement signed arithmetic modulo
// 2^192. Each translated moment, even with absolute coefficients, has
// magnitude < 2^(37 + 15*8 + 15) = 2^172, so its signed result is exact.
struct Wide {
    u64 low = 0, middle = 0, high = 0;
    Wide() = default;
    Wide(i128 x) : low(u64(x)), middle(u64(u128(x)>>64)), high(0-u64(x < 0)) {}

    void operator+=(Wide x) {
        const u128 l = u128(low) + x.low;
        const u128 m = u128(middle) + x.middle + (l >> 64);
        low = u64(l);
        middle = u64(m);
        high += x.high + (m >> 64);
    }
    void operator*=(u64 offset) {
        const u128 l = u128(low) * offset;
        const u128 m = u128(middle) * offset + (l >> 64);
        low = u64(l);
        middle = u64(m);
        high = high * offset + (m >> 64);
    }
};
static_assert(sizeof(Wide) == 24);

// Local coordinates make the per-coefficient operation much narrower.
// For t=0..127, |sum a*t^3| < 2^37 * (127*128/2)^2 < 2^63.
// For t=0..511, |sum a*t^8| < 2^(37 + 9*8 + 9) = 2^118.
// These bounds also cover absolute partial sums and all lower degrees.
static_assert(limit == (u64{1}<<36) && max_bin_width == (1<<15));
template<int D> constexpr u64 chunk = D == 3 ? 128 : 512;
template<int D> using Local = std::conditional_t<D == 3, i64, i128>;
template<int D> using Sum = std::conditional_t<D == 3, i128, Wide>;

template<int D>
void scalar(const i64* values, u64 base, u64 start, u64 size, Local<D>* local, u64& mass) {
    if (start == size) return;
    // Keep the partial sums independent of the input, including when the
    // scalar tail follows a vector prefix. The bounds above cover both.
    Local<D> sums[D+1]{};
    u64 absolute = 0;
    for (u64 t = start; t < size; ++t) {
        const i64 a = values[t];
        const u64 bound = 2*(base+t);
        if (u64(a) + bound > 2*bound)
            throw std::runtime_error("invalid signed coefficient");
        absolute += std::abs(a);
        Local<D> term = a;
        sums[0] += term;
        for (int j = 1; j <= D; ++j) {
            term *= Local<D>(t);
            sums[j] += term;
        }
    }
    for (int j = 0; j <= D; ++j) local[j] += sums[j];
    mass += absolute;
}

#if defined(__x86_64__) && defined(EIGHT_IFMA)
__attribute__((target("avx512f"), always_inline))
inline u64 reduce_words(__m512i v) {
    u64 parts[8];
    std::memcpy(parts, &v, sizeof(parts));
    u64 result = 0;
    for (u64 x : parts) result += x;
    return result;
}

__attribute__((target("avx512f"), always_inline))
inline __m512i checked_abs(__m512i a, __m512i bound) {
    // Compare as unsigned so even INT64_MIN is rejected before use.
    const __m512i m = _mm512_maskz_abs_epi64(0xff, a);
    if (_mm512_cmpgt_epu64_mask(m, bound))
        throw std::runtime_error("invalid signed coefficient");
    return m;
}

__attribute__((target("avx512f,avx512dq")))
void cubic(const i64* values, u64 base, u64 size, i64* local, u64& mass) {
    const __m512i lanes = _mm512_set_epi64(7, 6, 5, 4, 3, 2, 1, 0);
    __m512i totals[4]{}, m = _mm512_setzero_si512();
    const u64 full = size & ~u64{7};
    for (u64 i = 0; i < full; i += 8) {
        const __m512i t = _mm512_add_epi64(lanes, _mm512_set1_epi64(i));
        const __m512i n = _mm512_add_epi64(t, _mm512_set1_epi64(base));
        __m512i term = _mm512_loadu_si512(values+i);
        m = _mm512_add_epi64(m, checked_abs(term, _mm512_add_epi64(n, n)));
        totals[0] = _mm512_add_epi64(totals[0], term);
        for (int j = 1; j <= 3; ++j) {
            term = _mm512_maskz_mullo_epi64(0xff, term, t);
            totals[j] = _mm512_add_epi64(totals[j], term);
        }
    }
    for (int j = 0; j <= 3; ++j)
        local[j] = std::bit_cast<i64>(reduce_words(totals[j]));
    mass += reduce_words(m);
    scalar<3>(values, base, full, size, local, mass);
}

// x=a+2^37 lies in [0,2^38). Precompute the powers in radix 2^52
// and the offset to subtract for each complete prefix of eight lanes.
// This table is constant across curves, threads and bin positions.
struct OcticPowers {
    static constexpr u64 bias = u64{1} << 37;
    struct alignas(64) Group {
        u64 low[8][8], high[3][8];
    } group[chunk<8>/8]{};
    i128 correction[chunk<8>/8+1][9]{};

    constexpr OcticPowers() {
        for (u64 i = 0; i < chunk<8>/8; ++i) {
            for (int j = 0; j <= 8; ++j)
                correction[i+1][j] = correction[i][j];
            for (int lane = 0; lane < 8; ++lane) {
                u128 power = 1;
                correction[i+1][0] += bias;
                for (int j = 1; j <= 8; ++j) {
                    power *= 8*i + lane;
                    group[i].low[j-1][lane] = u64(power) & ((u64{1}<<52)-1);
                    if (j >= 6) group[i].high[j-6][lane] = u64(power >> 52);
                    correction[i+1][j] += i128(power * bias);
                }
            }
        }
    }
};
constexpr OcticPowers powers;

__attribute__((target("avx512f,avx512ifma")))
void octic(const i64* values, u64 base, u64 size, i128* local, u64& mass) {
    // The power needs a second digit only at j>=6. x*t fits one
    // digit. For j=6,7,8, the upper digit of t^j has <2^2, <2^11,
    // <2^20 respectively, so only j=8 needs a third product digit.
    // Low sums < 512*2^52, middle < 512*(2^52 + 2^38), top < 512*2^6.
    // Horizontal reductions fit a word before carrying into 128 bits.
    __m512i low[9]{}, middle[9]{};
    __m512i top = _mm512_setzero_si512(), m = _mm512_setzero_si512();
    const __m512i lanes = _mm512_set_epi64(14, 12, 10, 8, 6, 4, 2, 0);
    const u64 groups = size/8;
    for (u64 i = 0; i < groups; ++i) {
        const __m512i a = _mm512_loadu_si512(values+8*i);
        const __m512i bound = _mm512_add_epi64(lanes, _mm512_set1_epi64(2*(base+8*i)));
        m = _mm512_add_epi64(m, checked_abs(a, bound));
        const __m512i x = _mm512_add_epi64(a, _mm512_set1_epi64(OcticPowers::bias));
        low[0] = _mm512_add_epi64(low[0], x);
        const auto& p = powers.group[i];
#pragma GCC unroll 8
        for (int j = 1; j <= 8; ++j) {
            const __m512i l = _mm512_load_si512(p.low[j-1]);
            low[j] = _mm512_madd52lo_epu64(low[j], x, l);
            if (j > 1) middle[j] = _mm512_madd52hi_epu64(middle[j], x, l);
            if (j >= 6) {
                const __m512i h = _mm512_load_si512(p.high[j-6]);
                middle[j] = _mm512_madd52lo_epu64(middle[j], x, h);
                if (j == 8) top = _mm512_madd52hi_epu64(top, x, h);
            }
        }
    }
    for (int j = 0; j <= 8; ++j) {
        i128 sum = reduce_words(low[j]);
        if (j > 1) sum += i128(reduce_words(middle[j])) << 52;
        if (j == 8) sum += i128(reduce_words(top)) << 104;
        local[j] = sum - powers.correction[groups][j];
    }
    mass += reduce_words(m);
    scalar<8>(values, base, groups*8, size, local, mass);
}
#endif

template<int D>
auto reducer() -> void (*)(const i64*, u64, u64, Local<D>*, u64&) {
#if defined(__x86_64__) && defined(EIGHT_IFMA)
    if constexpr (D == 3) {
        if (__builtin_cpu_supports("avx512dq")) return cubic;
    } else {
        if (__builtin_cpu_supports("avx512ifma")) return octic;
    }
#endif
    return [](const i64* values, u64 base, u64 size, Local<D>* local, u64& mass) {
        scalar<D>(values, base, 0, size, local, mass);
    };
}

constexpr auto choose = [] {
    std::array<std::array<int, 9>, 9> c{};
    for (int k = 0; k <= 8; ++k) {
        c[k][0] = c[k][k] = 1;
        for (int j = 1; j < k; ++j) c[k][j] = c[k-1][j-1] + c[k-1][j];
    }
    return c;
}();

template<int D>
void translate(Sum<D>* sums, const Local<D>* local, u64 offset) {
    // Sum a*(offset+t)^k by Horner's rule on the binomial expansion.
    // Each coefficient fits signed 128 bits since C(k,j) <= 70 and
    // |local[j]| < 2^118. For k<=3 the whole bin needs <97 bits.
    for (int k = 0; k <= D; ++k) {
        Sum<D> part = i128(local[0]);
        for (int j = 1; j <= k; ++j) {
            part *= offset;
            part += i128(local[j]) * choose[k][j];
        }
        sums[k] += part;
    }
}

template<int Degree>
u64 moments(const i64* coefficients, u64 lo, u64 end, uint8_t* records, u64 capacity) {
    constexpr int bytes_per_sum = Degree == 3 ? 16 : 24;
    constexpr int stride = (Degree + 1) * bytes_per_sum + 8;
    const auto reduce = reducer<Degree>();
    u64 count = 0;
    for (u64 base = lo; base < end;) {
        if (count >= capacity / stride) throw std::runtime_error("moment result too small");
        const i64* values = coefficients + (base - lo);
        const u64 length = std::min(width(base), end - base);
        u64 mass = 0;
        Sum<Degree> sums[Degree+1]{};
        static_assert(sizeof(sums) == stride-8);
        // Every bin below 65536 has just its origin. All higher powers
        // vanish, including in a last bin clipped to a single term.
        if (length == 1) {
            const i64 a = values[0];
            if (a < -2*i64(base) || a > 2*i64(base))
                throw std::runtime_error("invalid signed coefficient");
            sums[0] = i128(a);
            mass = std::abs(a);
        } else for (u64 at = 0; at < length; at += chunk<Degree>) {
            const u64 size = std::min(chunk<Degree>, length-at);
            Local<Degree> local[Degree+1]{};
            if (size < 8) scalar<Degree>(values+at, base+at, 0, size, local, mass);
            else reduce(values+at, base+at, size, local, mass);
            if (at == 0) {
                for (int j = 0; j <= Degree; ++j) sums[j] = i128(local[j]);
            } else {
                translate<Degree>(sums, local, at);
            }
        }
        std::memcpy(records, sums, sizeof(sums));
        std::memcpy(records + stride - 8, &mass, sizeof(mass));
        records += stride;
        base += length;
        ++count;
    }
    return count;
}

}  // namespace

u64 eight::moment_records(const i64* coefficients, u64 lo, u64 end, int degree,
                          uint8_t* records, u64 capacity) {
    bytes(degree);
    return degree == 3 ? moments<3>(coefficients, lo, end, records, capacity)
                       : moments<8>(coefficients, lo, end, records, capacity);
}

extern "C" i64 eight_moments(const i64 *coefficients, u64 lo, u64 end,
                             int degree, uint8_t* records, u64 capacity) {
    return protect([&]() -> i64 {
        check_range(lo, end);
        return moment_records(coefficients, lo, end, degree, records, capacity);
    });
}
