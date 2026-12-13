// Rigorous contraction of exact signed sums. All real computations use
// outward enclosures; no floating-point sign decisions enter the protocol.
#include "native.hpp"
#include "sieve.hpp"
#include <flint/arb.h>
#include <flint/arb_hypgeom.h>
#include <flint/arf.h>
#include <flint/fmpz.h>
#include <cstdio>

using namespace eight;
namespace {

constexpr slong prec = 192;

struct Ball {
    arb_t v;
    Ball() { arb_init(v); }
    ~Ball() { arb_clear(v); }
    Ball(const Ball&) = delete;
};
struct Integer {
    fmpz_t v;
    Integer() { fmpz_init(v); }
    ~Integer() { fmpz_clear(v); }
    Integer(const Integer&) = delete;
};

void rate(Ball& c, const char *conductor) {
    Integer n;
    if (fmpz_set_str(n.v, conductor, 10) != 0 || fmpz_sgn(n.v) <= 0)
        throw std::invalid_argument("invalid conductor");
    Ball root;
    arb_set_fmpz(root.v, n.v);
    arb_sqrt(root.v, root.v, prec);
    arb_const_pi(c.v, prec);
    arb_mul_2exp_si(c.v, c.v, 1);
    arb_div(c.v, c.v, root.v, prec);
}

void e1(Ball& result, const Ball& z) {
    arb_neg(result.v, z.v);
    arb_hypgeom_ei(result.v, result.v, prec);
    arb_neg(result.v, result.v);
}

// The Python driver sums block results as signed arbitrary-precision
// numerators over 2^192. Round each endpoint outward one last time.
void endpoints(const Ball& input, Integer& lo, Integer& hi) {
    if (!arb_is_finite(input.v)) throw std::runtime_error("nonfinite enclosure");
    Ball scaled;
    arb_mul_2exp_si(scaled.v, input.v, prec);
    arf_t x;
    arf_init(x);
    arb_get_lbound_arf(x, scaled.v, prec + 16);
    arf_get_fmpz(lo.v, x, ARF_RND_FLOOR);
    arb_get_ubound_arf(x, scaled.v, prec + 16);
    arf_get_fmpz(hi.v, x, ARF_RND_CEIL);
    arf_clear(x);
}

void serialize(const Ball& input, char* out) {
    Integer lo, hi;
    endpoints(input, lo, hi);
    char* l = fmpz_get_str(nullptr, 10, lo.v);
    char* h = fmpz_get_str(nullptr, 10, hi.v);
    int size = std::snprintf(out, 512, "%s %s", l, h);
    flint_free(l);
    flint_free(h);
    if (size < 0 || size >= 512) throw std::runtime_error("out-of-range enclosure");
}

void unpack_integer(Ball& value, const uint8_t* data, size_t length) {
    i64 top;
    std::memcpy(&top, data + length - 8, 8);
    Integer z;
    fmpz_set_si(z.v, top);
    for (size_t i = length - 8; i != 0; i -= 8) {
        u64 limb;
        std::memcpy(&limb, data + i - 8, 8);
        fmpz_mul_2exp(z.v, z.v, 64);
        fmpz_add_ui(z.v, z.v, limb);
    }
    arb_set_fmpz(value.v, z.v);
}

struct Integrator {
    Ball c, sum, x, e, series, exponential, term, coefficient, partial, m;
    Ball constant, half_second, total, error, temp, first, second, chord, right, overlap;
    explicit Integrator(const char* n) { rate(c, n); }

    void bin(u64 base, u64 span, const uint8_t *record, int degree) {
        const size_t stride = bytes(degree);
        const size_t limb = (stride - 8) / (degree + 1);
        u64 mass;
        std::memcpy(&mass, record + stride - 8, 8);
        if (mass > 2 * (base + span) * (span + 1))
            throw std::runtime_error("bin mass exceeds coefficient bound");
        if (!mass) {
            for (size_t i = 0; i < stride - 8; ++i)
                if (record[i]) throw std::runtime_error("zero bin has nonzero moments");
            return;
        }

        arb_mul_ui(x.v, c.v, base, prec);
        e1(e, x);
        arb_mul_2exp_si(constant.v, e.v, 1);
        arb_div_ui(constant.v, constant.v, base, prec);
        unpack_integer(first, record, limb);
        if (span == 0) {
            arb_addmul(sum.v, first.v, constant.v, prec);
            return;
        }
        arb_mul(total.v, first.v, constant.v, prec);
        arb_neg(exponential.v, x.v);
        arb_exp(exponential.v, exponential.v, prec);
        arb_one(term.v);
        arb_one(series.v);
        arb_set_ui(partial.v, 2);
        arb_div_ui(partial.v, partial.v, base, prec);
        // (-1)^j f^(j)(b)/j! for f(b)=2 E_1(cb)/b, z=cb, equals
        // 2/b^(j+1) [ E_1(z) + exp(-z) sum_{i=1}^j (sum_{h<i} z^h/h!)/i ].
        // Complete monotonicity bounds the remainder on [b,b+span]
        // by the next derivative at the left endpoint times span^(d+1).
        for (int j = 1; j <= degree+1; ++j) {
            arb_mul(temp.v, exponential.v, series.v, prec);
            arb_div_ui(temp.v, temp.v, j, prec);
            arb_add(e.v, e.v, temp.v, prec);
            arb_div_ui(partial.v, partial.v, base, prec);
            arb_mul(coefficient.v, partial.v, e.v, prec);
            if (j == degree+1) break;
            unpack_integer(m, record + j*limb, limb);
            if (j == 1) arb_set(second.v, m.v);
            if (j == 2) arb_set(half_second.v, coefficient.v);
            if (j % 2) arb_submul(total.v, coefficient.v, m.v, prec);
            else arb_addmul(total.v, coefficient.v, m.v, prec);
            arb_mul(term.v, term.v, x.v, prec);
            arb_div_ui(term.v, term.v, j, prec);
            arb_add(series.v, series.v, term.v, prec);
        }
        arb_set_ui(error.v, span);
        arb_pow_ui(error.v, error.v, degree+1, prec);
        arb_mul(error.v, error.v, coefficient.v, prec);
        arb_mul_ui(error.v, error.v, mass, prec);
        arb_add_error(total.v, error.v);

        // A separate straight chord interpolation uses only M0, M1,
        // the endpoint values and max f'' * span^2 / 8.
        arb_mul_ui(temp.v, c.v, base + span, prec);
        e1(right, temp);
        arb_mul_2exp_si(right.v, right.v, 1);
        arb_div_ui(right.v, right.v, base + span, prec);
        arb_sub(chord.v, right.v, constant.v, prec);
        arb_div_ui(chord.v, chord.v, span, prec);
        arb_mul(chord.v, chord.v, second.v, prec);
        arb_addmul(chord.v, first.v, constant.v, prec);
        arb_mul_ui(error.v, half_second.v, span * span, prec);
        arb_mul_ui(error.v, error.v, mass, prec);
        arb_mul_2exp_si(error.v, error.v, -2);
        arb_add_error(chord.v, error.v);
        if (!arb_intersection(overlap.v, total.v, chord.v, prec))
            throw std::runtime_error("Taylor and chord enclosures disagree");
        arb_add(sum.v, sum.v, overlap.v, prec);
    }
};

}  // namespace

extern "C" i64 eight_contract(const char* conductor, u64 lo, u64 end,
                              int degree, const uint8_t* records, u64 size, char* out) {
    return protect([&]() -> i64 {
        check_range(lo, end);
        Integrator model(conductor);
        const u64 stride = bytes(degree);
        u64 i = 0;
        for (u64 base = lo; base < end;) {
            if (i + stride > size) throw std::runtime_error("incomplete moments");
            u64 length = std::min(width(base), end - base);
            model.bin(base, length-1, records+i, degree);
            base += length;
            i += stride;
        }
        if (i != size) throw std::runtime_error("trailing moment data");
        serialize(model.sum, out);
        return i / stride;
    });
}

extern "C" i64 eight_tail(const char* conductor, u64 n, char* out) {
    return protect([&]() -> i64 {
        if (!n || n >= limit) throw std::invalid_argument("invalid tail");
        Ball c, x, q, delta, y, root, t, s, h, denominator;
        rate(c, conductor);
        // Sum d(m) over n < m <= n+j using the Dirichlet hyperbola.
        // S_j <= 2sqrt(n) + (2+log n+1/sqrt(n))j + j^2/n.
        // d(m)*sqrt(m) bounds |a_m|, E_1(cm) <= q^m/(cm).
        // Geometric summation by parts uses delta * sum_{j>=1} S_j q^j.
        arb_neg(x.v, c.v);
        arb_exp(q.v, x.v, prec);
        arb_one(delta.v);
        arb_sub(delta.v, delta.v, q.v, prec);
        if (!arb_is_positive(delta.v)) throw std::runtime_error("inadequate tail precision");
        arb_set_ui(x.v, n);
        arb_sqrt(root.v, x.v, prec);
        arb_log(t.v, x.v, prec);
        arb_add_ui(t.v, t.v, 2, prec);
        arb_inv(h.v, root.v, prec);
        arb_add(t.v, t.v, h.v, prec);
        arb_div(t.v, t.v, delta.v, prec);
        arb_mul_2exp_si(s.v, root.v, 1);
        arb_add(s.v, s.v, t.v, prec);
        arb_add_ui(h.v, q.v, 1, prec);
        arb_div_ui(h.v, h.v, n, prec);
        arb_div(h.v, h.v, delta.v, prec);
        arb_div(h.v, h.v, delta.v, prec);
        arb_add(s.v, s.v, h.v, prec);
        arb_pow_ui(y.v, q.v, n+1, prec);
        arb_mul(s.v, s.v, y.v, prec);
        arb_mul_2exp_si(s.v, s.v, 1);
        arb_mul(denominator.v, c.v, root.v, prec);
        arb_mul_ui(denominator.v, denominator.v, n, prec);
        arb_div(s.v, s.v, denominator.v, prec);
        serialize(s, out);
        return 0;
    });
}

namespace {
// q>P occurs at most once because (P+1)^2>T. Keep cancellations
// in the signed cofactor sum for each fixed quotient floor(T/q).
void missing_slab(Ball& H, const Ball& c, u64 lo, u64 end, u64 kmax,
                  u64 count, const i64* prefix) {
    Ball left, right, first, last, both, weighted, z;
    arb_zero(H.v);
    for (u64 k = 1; k <= kmax; ++k) {
        i64 a = prefix[k-1];
        if (!a) continue;
        arb_mul_ui(left.v, c.v, k * lo, prec);
        arb_mul_ui(right.v, c.v, k * (end-1), prec);
        e1(first, left);
        e1(last, right);
        arb_union(both.v, first.v, last.v, prec);
        arb_mul_si(weighted.v, both.v, a, prec);
        arb_div_ui(weighted.v, weighted.v, k, prec);
        arb_add(H.v, H.v, weighted.v, prec);
    }
    arb_abs(H.v, H.v);
    arb_set_ui(z.v, lo);
    arb_sqrt(z.v, z.v, prec);
    arb_div(H.v, H.v, z.v, prec);
    arb_mul_ui(H.v, H.v, 4*count, prec);
}

void check_missing(u64 lo, u64 end, u64 stop, u64 length) {
    check_range(lo, end);
    if (end-1 > stop || stop >= limit || stop/lo > length || stop/lo >= lo)
        throw std::invalid_argument("incomplete missing-prime slab");
}
}  // namespace

extern "C" i64 eight_missing(const char* conductor, u64 lo, u64 end, u64 stop, u64 count,
                             const i64* prefix, u64 length, char* out) {
    return protect([&]() -> i64 {
        check_missing(lo, end, stop, length);
        if (!count || count > end - lo || stop/lo != stop/(end-1))
            throw std::invalid_argument("incomplete missing-prime slab");
        Ball c, H;
        rate(c, conductor);
        missing_slab(H, c, lo, end, stop/lo, count, prefix);
        serialize(H, out);
        return 0;
    });
}

// A single foreign call owns one durable block. Round each nonempty slab
// separately before adding, exactly as in the independent Python traversal.
extern "C" i64 eight_omission_block(const char* conductor, u64 lo, u64 end, u64 stop,
                                    const i64* prefix, u64 length, char* out) {
    return protect([&]() -> i64 {
        check_missing(lo, end, stop, length);
        Ball c, H;
        rate(c, conductor);
        Integer lower, upper, total;
        u64 count = 0;
        for (u64 at = lo; at < end;) {
            const u64 kmax = stop/at;
            const u64 span = std::clamp<u64>(at/512, 1, 1 << 18);
            const u64 next = std::min({end, stop/kmax + 1, at + span});
            u64 n = 0;
            primes(at, next, [&](u64) { ++n; });
            if (n) {
                missing_slab(H, c, at, next, kmax, n, prefix);
                endpoints(H, lower, upper);
                if (fmpz_sgn(upper.v) < 0)
                    throw std::runtime_error("negative missing-prime bound");
                fmpz_add(total.v, total.v, upper.v);
                count += n;
            }
            at = next;
        }
        if (fmpz_sizeinbase(total.v, 10) >= 512)
            throw std::runtime_error("out-of-range missing-prime bound");
        fmpz_get_str(out, 10, total.v);
        return count;
    });
}
