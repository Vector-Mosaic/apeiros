#pragma once

// Header-only C++20 tools for finite computations. See arithmetic.md.
#include <algorithm>
#include <bit>
#include <charconv>
#include <cstdint>
#include <istream>
#include <limits>
#include <optional>
#include <span>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace research::arithmetic {
using u32 = std::uint32_t;
using u64 = std::uint64_t;
using i64 = std::int64_t;

// Strict decimal arguments and table entries. No unsigned wrap or trailing junk.
template<class Integer>
Integer decimal(std::string_view text) {
    if (text.empty()) throw std::invalid_argument("missing decimal integer");
    Integer value{};
    auto [end, error] = std::from_chars(text.data(), text.data() + text.size(), value);
    if (error != std::errc{} || end != text.data() + text.size())
        throw std::invalid_argument("expected an in-range decimal integer");
    return value;
}

// Canonical representatives in [0,m). The arithmetic accepts unreduced u32
// values too. Use normalize for signed inputs and reduce for full-width products.
class Modulus {
    u32 m_;
    u64 reciprocal_;

public:
    explicit Modulus(u64 m) {
        if (m < 2 || m > UINT32_MAX) throw std::invalid_argument("modulus outside [2,2^32)");
        m_ = u32(m);
        reciprocal_ = u64((__uint128_t(1) << 64) / m_);
    }
    u32 value() const { return m_; }
    u32 reduce(u64 x) const {
        // Rounding the reciprocal down loses less than one quotient unit.
        u64 q = u64((__uint128_t(x) * reciprocal_) >> 64);
        u64 r = x - q * m_;
        return u32(r >= m_ ? r - m_ : r);
    }
    u32 normalize(i64 x) const {
        if (x >= 0) return reduce(u64(x));
        u32 r = reduce(0 - u64(x));
        return r ? m_ - r : 0;
    }
    u32 add(u32 a, u32 b) const { return reduce(u64(a) + b); }
    u32 sub(u32 a, u32 b) const { return normalize(i64(a) - b); }
    u32 mul(u32 a, u32 b) const { return reduce(u64(a) * b); }
    u32 power(u32 a, u64 exponent) const {
        u32 x = 1;
        while (exponent) {
            if (exponent & 1) x = mul(x, a);
            a = mul(a, a);
            exponent >>= 1;
        }
        return x;
    }
    // The two coefficients follow Euclid's remainders modulo m. A nonunit
    // (including 0 in a prime field) has no inverse.
    std::optional<u32> inverse(u32 a) const {
        u32 r = m_, s = reduce(a), t = 0, u = 1;
        while (s) {
            const u32 q = r / s, v = sub(t, mul(q, u));
            r -= q * s;
            std::swap(r, s);
            t = u;
            u = v;
        }
        if (r != 1) return std::nullopt;
        return t;
    }
};

namespace detail {
inline const std::vector<u32>& divisors() {
    static const auto table = [] {
        std::vector<u32> primes;
        std::vector<bool> composite(1 << 16);
        for (u64 i = 2; i < composite.size(); ++i) {
            if (composite[i]) continue;
            primes.push_back(u32(i));
            for (u64 j = i*i; j < composite.size(); j += i) composite[j] = true;
        }
        return primes;
    }();
    return table;
}
} // namespace detail

class PrimeField : public Modulus {
public:
    explicit PrimeField(u64 p) : Modulus(p) {
        for (u64 d : detail::divisors()) {
            if (d*d > p) break;
            if (p % d == 0) throw std::invalid_argument("field modulus is composite");
        }
    }
};

// Generate exact prime labels once. The segment workspace is independent
// of interval width. The labels remain usable for multiple coefficient sets.
class PrimeRange {
    std::vector<u32> labels_;

public:
    PrimeRange(u64 first, u64 end) {
        if (first > end || end > (u64(1) << 32))
            throw std::invalid_argument("bad half-open prime interval");
        if (first <= 2 && 2 < end) labels_.push_back(2);
        constexpr u64 span = 1 << 16;
        std::vector<unsigned char> marked(span / 2);
        for (u64 lo = std::max<u64>(3, first | 1); lo < end; lo += span) {
            const u64 hi = std::min(end, lo + span);
            const u64 count = (hi - lo + 1) / 2;
            std::fill_n(marked.begin(), count, 0);
            for (u64 p : detail::divisors()) {
                if (p == 2) continue;
                if (p*p >= hi) break;
                u64 n = std::max(p*p, ((lo+p-1) / p) * p);
                if (!(n & 1)) n += p;
                for (u64 j = (n-lo) / 2; j < count; j += p) marked[j] = 1;
            }
            for (u64 j = 0; j < count; ++j)
                if (!marked[j]) labels_.push_back(u32(lo + 2*j));
        }
    }
    std::span<const u32> labels() const & { return labels_; }
    std::span<const u32> labels() const && = delete;

    // Ordered (prime, signed coefficient) pairs, with exactly one per prime.
    // Matching the mathematical model and the captured file is a separate check.
    std::vector<i64> read_coefficients(std::istream& input) const {
        std::vector<i64> values;
        values.reserve(labels_.size());
        std::string label, value;
        for (u32 p : labels_) {
            if (!(input >> label >> value) || decimal<u32>(label) != p)
                throw std::invalid_argument("missing or out-of-order prime coefficient");
            values.push_back(decimal<i64>(value));
        }
        if ((input >> label) || input.bad() || !input.eof())
            throw std::invalid_argument("extra coefficient or unreadable input");
        return values;
    }
};

// Build a(1)..a(limit) from a(p^e). Each slot receives one factor for
// every prime dividing it, using exactly its valuation. Index 0 is unused.
template<class PrimePower>
std::vector<i64> multiplicative_table(u32 limit, PrimePower local) {
    std::vector<i64> result(u64(limit) + 1, 1);
    result[0] = 0;
    PrimeRange primes(2, std::max<u64>(2, u64(limit) + 1));
    for (u64 p : primes.labels()) {
        u64 pk = p;
        for (unsigned e = 1; pk <= limit; ++e, pk *= p) {
            const auto value = local(u32(p), e, u32(pk));
            if (!std::in_range<i64>(value)) throw std::overflow_error("prime power exceeds int64");
            const i64 factor = i64(value);
            const u64 step = pk * p;
            for (u64 start = 0; start <= limit; start += step) {
                const u64 end = std::min(start + step, u64(limit) + 1);
                for (u64 n = start + pk; n < end; n += pk) {
                    if (__builtin_mul_overflow(result[n], factor, &result[n]))
                        throw std::overflow_error("multiplicative coefficient exceeds int64");
                }
            }
        }
    }
    return result;
}

class QuadraticCharacter {
    PrimeField field_;
    std::vector<std::int8_t> table_;

public:
    explicit QuadraticCharacter(PrimeField field) : field_(field) {
        const u32 p = field.value();
        if (p == 2) throw std::invalid_argument("quadratic character requires an odd prime");
        table_.assign(p, -1);
        table_[0] = 0;
        u64 square = 0;
        for (u64 x = 1; x <= (p-1)/2; ++x) {
            square += 2*x - 1;
            if (square >= p) square -= p;
            table_[square] = 1;
        }
    }
    int operator()(u32 a) const { return table_[a < field_.value() ? a : field_.reduce(a)]; }
};

// c[0] is the constant coefficient. Consecutive values require only
// additions once the leading forward differences have been computed.
class Polynomial {
    Modulus ring_;
    std::vector<u32> coeff_;

public:
    Polynomial(Modulus ring, std::span<const i64> coeff) : ring_(ring) {
        if (coeff.empty()) throw std::invalid_argument("empty polynomial");
        coeff_.reserve(coeff.size());
        for (i64 c : coeff) coeff_.push_back(ring.normalize(c));
        while (coeff_.size() > 1 && !coeff_.back()) coeff_.pop_back();
    }
    u32 operator()(u32 x) const {
        u32 y = coeff_.back();
        for (std::size_t i = coeff_.size() - 1; i > 0; --i)
            y = ring_.reduce(u64(y) * x + coeff_[i-1]);
        return y;
    }
    template<class Visit>
    void scan(i64 first, u64 count, Visit visit) const {
        if (!count) return;
        std::vector<u32> delta(std::min<u64>(count, coeff_.size()));
        u32 x = ring_.normalize(first);
        for (u32& v : delta) {
            v = (*this)(x);
            x = ring_.add(x, 1);
        }
        for (std::size_t k = 1; k < delta.size(); ++k)
            for (std::size_t i = delta.size() - 1; i >= k; --i)
                delta[i] = ring_.sub(delta[i], delta[i-1]);
        const u64 m = ring_.value();
        for (u64 n = 0; n < count; ++n) {
            visit(delta.front());
            for (std::size_t i = 1; i < delta.size(); ++i) {
                const u64 sum = u64(delta[i-1]) + delta[i];
                delta[i-1] = u32(sum >= m ? sum - m : sum);
            }
        }
    }
};

// An arbitrary periodic predicate, packed with 63 extra bits for unaligned
// reads. Neither coprime periods nor any particular kind of predicate is needed.
class ResidueMask {
    Modulus period_;
    std::vector<u64> words_;

public:
    template<class Keep>
    ResidueMask(Modulus period, Keep keep)
        : period_(period), words_((u64(period.value()) + 63) / 64 + 1) {
        const u64 m = period.value();
        for (u64 i = 0; i < m + 63; ++i) {
            const bool set = i < m ? bool(keep(u32(i)))
                                   : (words_[(i-m)/64] >> ((i-m)%64)) & 1;
            words_[i/64] |= u64(set) << (i%64);
        }
    }
    u64 block(i64 first) const {
        const u32 offset = period_.normalize(first);
        const u32 j = offset / 64, shift = offset % 64;
        return shift ? (words_[j] >> shift) | (words_[j+1] << (64-shift)) : words_[j];
    }
};

template<class Visit>
void visit_congruent(i64 first, i64 end, std::span<const ResidueMask* const> masks, Visit visit) {
    if (end < first) throw std::invalid_argument("reversed congruence interval");
    for (const auto* mask : masks)
        if (!mask) throw std::invalid_argument("missing residue mask");
    while (first < end) {
        const u64 left = u64(end) - u64(first);
        u64 bits = left < 64 ? (u64(1) << left) - 1 : UINT64_MAX;
        for (const auto* mask : masks) {
            bits &= mask->block(first);
            if (!bits) break;
        }
        while (bits) {
            visit(first + std::countr_zero(bits));
            bits &= bits - 1;
        }
        if (left <= 64) break;
        first += 64;
    }
}
} // namespace research::arithmetic
