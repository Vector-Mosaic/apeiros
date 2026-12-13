// Transform one authenticated prime-ordered source slice. The Python
// planner proves the rational twist and prepares the exceptional primes.
#include "native.hpp"
#include "sieve.hpp"
#include <bit>

using namespace eight;

namespace {

// Return the sign bit of (p/q) for an odd prime factor q. Strip powers
// of two and use quadratic reciprocity. This branch avoids a residue
// array proportional to a potentially 64-bit q.
inline unsigned symbol_bit(u64 p, u64 q) {
    u64 x = p % q, y = q;
    unsigned bit = 0;
    while (x) {
        unsigned zeros = std::countr_zero(x);
        x >>= zeros;
        if ((zeros & 1) && ((y & 7) == 3 || (y & 7) == 5)) bit ^= 1;
        if (x < y) {
            bit ^= unsigned((x & y & 2) >> 1);
            std::swap(x, y);
        }
        x -= y;
    }
    if (y != 1) throw std::invalid_argument("nonunit twist character outside exceptions");
    return bit;
}

struct Character {
    // Includes (-1/p), (2/p), and all odd reciprocity corrections,
    // folded into the sign for each residue modulo eight.
    unsigned mod8;
    const u64* odd;
    const uint8_t* bits;
    u64 small, count;

    int operator()(u64 p, int ap) const {
        unsigned negative = (mod8 >> (p & 7)) & 1;
        const uint8_t* row = bits;
        for (u64 i = 0; i < small; ++i) {
            unsigned bit = row[p % odd[i]];
            if (bit > 1) throw std::invalid_argument("nonunit twist character outside exceptions");
            negative ^= bit;
            row += odd[i];
        }
        for (u64 i = small; i < count; ++i) negative ^= symbol_bit(p, odd[i]);
        return negative ? -ap : ap;
    }
};

}  // namespace

// The source may extend beyond end when the target has a shorter final
// block. Check the full source count and all exceptional source values
// even in the clipped portion. Output always fits the input trace count.
extern "C" i64 eight_twist(
    const int32_t* source, u64 size, u64 lo, u64 end, u64 source_end,
    const u64* exceptions, const int32_t* expected, const int32_t* replacement,
    u64 special_count, unsigned mod8, const u64* odd, u64 count,
    const uint8_t* bits, u64 table_size, int32_t* target) {
    return protect([&]() -> i64 {
        check_range(lo, source_end);
        if (lo < 2 || lo >= end || end > source_end || special_count < 2 ||
            exceptions[0] != 2 || exceptions[1] != 3 || mod8 > 255)
            throw std::invalid_argument("invalid twist slice");
        u64 small = 0;
        for (u64 i = 0; i < count; ++i) {
            u64 q = odd[i];
            if (q < 3 || !(q & 1) || (i && q <= odd[i-1]))
                throw std::invalid_argument("invalid twist factor");
            if (table_size >= q) {
                table_size -= q;
                ++small;
            }
        }
        if (table_size) throw std::invalid_argument("invalid twist residue table");
        Character sign{mod8, odd, bits, small, count};
        u64 in = 0, out = 0;
        const auto last = exceptions + special_count;
        auto at = std::lower_bound(exceptions, last, lo);
        primes(lo, source_end, [&](u64 p) {
            if (in >= size) throw std::invalid_argument("short source trace stream");
            i64 ap = source[in++];
            if (ap*ap > i64(4*p)) throw std::invalid_argument("source outside Hasse bound");
            if (at != last && *at == p) {
                const u64 i = at++ - exceptions;
                if (expected[i] != std::numeric_limits<int32_t>::max() && expected[i] != ap)
                    throw std::invalid_argument("source exceptional trace mismatch");
                if (p < end) {
                    i64 value = replacement[i];
                    if (value*value > i64(4*p))
                        throw std::invalid_argument("invalid target exceptional trace");
                    target[out++] = int32_t(value);
                }
            } else if (p < end) {
                if (p <= 3) throw std::invalid_argument("missing small-prime trace");
                target[out++] = sign(p, int32_t(ap));
            }
        });
        if (in != size) throw std::invalid_argument("extra source traces");
        return i64(out);
    });
}
