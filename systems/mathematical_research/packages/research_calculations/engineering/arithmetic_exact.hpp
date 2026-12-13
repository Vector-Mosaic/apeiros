#pragma once

#include "arithmetic.hpp"
#include <gmpxx.h>
#include <numeric>
#include <utility>

namespace research::arithmetic {
static_assert(sizeof(long) == 8); // Linux SDK. GMP's signed scalar is long.

inline mpq_class rational(const mpz_class& n, const mpz_class& d) {
    if (d == 0) throw std::invalid_argument("zero rational denominator");
    mpq_class q(n, d);
    q.canonicalize();
    return q;
}

inline std::optional<mpz_class> integer_root(const mpz_class& n) {
    if (n < 0 || !mpz_perfect_square_p(n.get_mpz_t())) return std::nullopt;
    mpz_class r;
    mpz_sqrt(r.get_mpz_t(), n.get_mpz_t());
    return r;
}

inline std::optional<mpq_class> rational_root(const mpz_class& n, const mpz_class& d) {
    const mpq_class q = rational(n, d);
    const auto a = integer_root(q.get_num());
    if (!a) return std::nullopt;
    const auto b = integer_root(q.get_den());
    if (!b) return std::nullopt;
    return rational(*a, *b);
}

// Evaluate P(x)/scale independently in Q, including checks of proposed
// witnesses from other methods. Supply canonical rational arguments.
inline mpq_class evaluate(std::span<const mpz_class> coefficients, const mpz_class& scale,
                          const mpq_class& x) {
    if (coefficients.empty() || scale == 0) throw std::invalid_argument("undefined polynomial");
    mpq_class y(coefficients.back());
    for (std::size_t i = coefficients.size()-1; i; --i)
        y = y * x + coefficients[i-1];
    y /= scale;
    return y;
}

struct SquareCounts {
    u64 candidates = 0; // after periodic masks, before the full gcd
    u64 tested = 0;     // reduced candidates checked as exact integers
    u64 hits = 0;       // independently substituted rational witnesses
};

// For x = a/b, let k = ceil(deg(P)/2). Then
//   P(x)/scale = (scale * b^(2k) * P(a/b)) / (scale * b^k)^2.
// All filters operate on the integer numerator without ever inverting b.
class SquareSearch {
    struct Local {
        Modulus ring;
        std::vector<ResidueMask> rows; // indexed by b mod m
    };
    std::vector<mpz_class> coefficients_;
    mpz_class scale_;
    std::size_t k_;
    std::vector<Local> filters_;

    Local prepare(Modulus ring) const {
        const u32 m = ring.value();
        std::vector<bool> squares(m);
        for (u64 t = 0; t <= m/2; ++t) squares[ring.mul(u32(t), u32(t))] = true;
        const u32 s = u32(mpz_fdiv_ui(scale_.get_mpz_t(), m));
        std::vector<u32> reduced;
        for (const auto& c : coefficients_)
            reduced.push_back(ring.mul(s, u32(mpz_fdiv_ui(c.get_mpz_t(), m))));

        Local local{ring, {}};
        local.rows.reserve(m);
        std::vector<i64> row(reduced.size());
        for (u32 b = 0; b < m; ++b) {
            u32 power = coefficients_.size() % 2 ? 1 : b;
            for (std::size_t i = reduced.size(); i > 0; --i) {
                row[i-1] = ring.mul(reduced[i-1], power);
                power = ring.mul(power, b);
            }
            const Polynomial polynomial(ring, row);
            const u32 common = std::gcd(b, m);
            local.rows.emplace_back(ring, [&](u32 a) {
                return squares[polynomial(a)] && std::gcd(a, common) == 1;
            });
        }
        return local;
    }

public:
    // Small periods pay for O(sum m^2) preprocessing when reused over many
    // rows. An empty list gives the same exact search with no congruences.
    SquareSearch(std::vector<mpz_class> coefficients, mpz_class scale,
                 std::span<const u32> periods = {})
        : coefficients_(std::move(coefficients)), scale_(std::move(scale)),
          k_(coefficients_.size()/2) {
        if (coefficients_.empty() || (coefficients_.size() > 1 && coefficients_.back() == 0))
            throw std::invalid_argument("empty polynomial or zero leading coefficient");
        if (scale_ <= 0) throw std::invalid_argument("scale must be positive");
        for (u32 m : periods) filters_.push_back(prepare(Modulus(m)));
    }

    // A fixed positive denominator and half-open signed numerator interval.
    // Different rows can share this read-only object. Emit the nonnegative root.
    template<class Emit>
    SquareCounts row(u64 b, i64 first, i64 end, Emit emit) const {
        if (!b || first > end) throw std::invalid_argument("bad denominator or numerator interval");
        std::vector<const ResidueMask*> masks;
        for (const auto& local : filters_) masks.push_back(&local.rows[local.ring.reduce(b)]);

        mpz_class power = scale_, denominator;
        std::vector<mpz_class> c(coefficients_.size());
        if (c.size() % 2 == 0) power *= b;
        for (std::size_t i = c.size(); i; --i) {
            c[i-1] = power * coefficients_[i-1];
            if (i-1 == k_) denominator = power;
            if (i > 1) power *= b;
        }
        mpz_class value;
        SquareCounts counts;
        visit_congruent(first, end, masks, [&](i64 a) {
            ++counts.candidates;
            const u64 abs_a = a < 0 ? 0 - u64(a) : u64(a);
            if (std::gcd(abs_a, b) != 1) return;
            ++counts.tested;
            value = c.back();
            for (std::size_t i = c.size()-1; i; --i)
                value = value * a + c[i-1];
            if (auto r = integer_root(value)) {
                const mpq_class y = rational(*r, denominator);
                if (y*y != evaluate(coefficients_, scale_, rational(mpz_class(a), mpz_class(b))))
                    throw std::logic_error("witness failed exact substitution");
                emit(a, y);
                ++counts.hits;
            }
        });
        return counts;
    }
};
} // namespace research::arithmetic
