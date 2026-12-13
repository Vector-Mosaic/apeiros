// Staging fixed-point preparation for the 106-coefficient Cartesian jets.
#pragma once

#include <array>
#include <bit>
#include <cstdint>
#include <cstring>

#include <flint/acb.h>
#include <flint/arf.h>
#include <flint/fmpz.h>

namespace fixed_prepare {

constexpr slong precision = 320;
struct Number { uint64_t d[4]; };
struct Complex { Number re, im; };
static_assert(sizeof(Number) == 32 && sizeof(Complex) == 64 &&
              sizeof(slong) == 8 && std::endian::native == std::endian::little);

struct Worker {
private:
    static constexpr int terms = 180, q = 180;

    struct Integer {
        fmpz_t v;
        Integer() { fmpz_init(v); }
        Integer(const Integer &) = delete;
        ~Integer() { fmpz_clear(v); }

        void read(const unsigned char *src) {
            slong high;
            std::memcpy(&high, src+56, 8);
            fmpz_set_si(v, high);
            for (int j = 48; j >= 0; j -= 8) {
                ulong low;
                std::memcpy(&low, src+j, 8);
                fmpz_mul_2exp(v, v, 64);
                fmpz_add_ui(v, v, low);
            }
        }

        // For negative values the residue is nonnegative and the floor
        // quotient stays signed. Only the low three digits are reduced.
        bool emit(Number &out) {
            if (fmpz_bits(v) > q+18) return false;
            for (int k = 0; k < 3; ++k) {
                out.d[k] = fmpz_fdiv_ui(v, 1UL << 52);
                fmpz_fdiv_q_2exp(v, v, 52);
            }
            // The checked magnitude leaves at most 42 bits plus sign.
            out.d[3] = static_cast<uint64_t>(fmpz_get_si(v));
            return true;
        }
    };

    std::array<Integer, 7> parts;
    Integer lhs, rhs, height;
    arb_ptr scale = _arb_vec_init(terms);
    arb_t scaled, delta, limit, tolerance;
    arf_t twice;

    bool coefficient(const arb_t x, int j, Number &out) {
        arb_mul(scaled, x, scale+j, precision);
        if (!arb_is_finite(scaled)) return false;
        arb_abs(delta, scaled);
        // Reject oversized inputs before allocating a large integer. emit()
        // checks the strict 2^18 magnitude limit on the encoded value.
        if (!arb_lt(delta, limit)) return false;
        arf_mul_2exp_si(twice, arb_midref(scaled), 1);
        arf_get_fmpz(lhs.v, twice, ARF_RND_FLOOR);
        fmpz_add_ui(lhs.v, lhs.v, 1);
        fmpz_fdiv_q_2exp(lhs.v, lhs.v, 1);
        // This includes source uncertainty, division by j!, and rounding.
        // 2^16 Q180 units are 2^-164 in the original chart coefficient.
        arb_sub_fmpz(delta, scaled, lhs.v, precision);
        arb_abs(delta, delta);
        return arb_le(delta, tolerance) && lhs.emit(out);
    }

    bool admissible() {
        const auto h = parts[6].v;
        if (fmpz_sgn(h) <= 0) return false;
        // |beta|^2 <= 2/81.
        fmpz_mul(lhs.v, parts[0].v, parts[0].v);
        fmpz_addmul(lhs.v, parts[1].v, parts[1].v);
        fmpz_mul_ui(lhs.v, lhs.v, 81);
        fmpz_mul(rhs.v, h, h);
        fmpz_mul_ui(rhs.v, rhs.v, 2);
        if (fmpz_cmp(lhs.v, rhs.v) > 0) return false;
        // Im(mu) = -|mu|^2 implies |mu| <= 1 and |1-2i mu| = 1.
        fmpz_mul(lhs.v, parts[4].v, parts[4].v);
        fmpz_addmul(lhs.v, parts[5].v, parts[5].v);
        fmpz_addmul(lhs.v, parts[5].v, h);
        if (fmpz_sgn(lhs.v)) return false;
        // lambda = (1+Im(beta)) (1-2i mu). The positive real height
        // ratio is thus exactly |lambda| and must be at most 10/9.
        fmpz_add(height.v, h, parts[1].v);
        if (fmpz_sgn(height.v) <= 0) return false;
        fmpz_mul_ui(lhs.v, height.v, 9);
        fmpz_mul_ui(rhs.v, h, 10);
        if (fmpz_cmp(lhs.v, rhs.v) > 0) return false;
        fmpz_mul_ui(rhs.v, parts[5].v, 2);
        fmpz_add(rhs.v, rhs.v, h);
        fmpz_mul(rhs.v, rhs.v, height.v);
        fmpz_mul(lhs.v, h, parts[2].v);
        if (!fmpz_equal(lhs.v, rhs.v)) return false;
        fmpz_mul_ui(rhs.v, parts[4].v, 2);
        fmpz_mul(rhs.v, rhs.v, height.v);
        fmpz_addmul(rhs.v, h, parts[3].v);
        return !fmpz_sgn(rhs.v);
    }

public:
    Worker() {
        arb_init(scaled);
        arb_init(delta);
        arb_init(limit);
        arb_init(tolerance);
        arf_init(twice);
        arb_one(limit);
        arb_mul_2exp_si(limit, limit, q+19);
        arb_one(tolerance);
        arb_mul_2exp_si(tolerance, tolerance, q-164);
        // scale[j] encloses 2^180/j! for all charts using this worker.
        arb_one(scale);
        arb_mul_2exp_si(scale, scale, q);
        for (int j = 1; j < terms; ++j)
            arb_div_ui(scale+j, scale+j-1, j, precision);
    }

    Worker(const Worker &) = delete;
    Worker &operator=(const Worker &) = delete;
    ~Worker() {
        _arb_vec_clear(scale, terms);
        arb_clear(scaled);
        arb_clear(delta);
        arb_clear(limit);
        arb_clear(tolerance);
        arf_clear(twice);
    }

    // The horizontal transform presents j! H_j directly in degree order.
    // Verify both components before transport can consume the chart table.
    bool chart_term(acb_srcptr entry, int j, Complex &out) {
        return entry && j>=0 && j<terms &&
               coefficient(acb_realref(entry), j, out.re) &&
               coefficient(acb_imagref(entry), j, out.im);
    }

    bool coordinates(const unsigned char *raw, Complex *values) {
        if (!raw || !values) return false;
        for (int j = 0; j < 7; ++j) parts[j].read(raw+64*j);
        if (!admissible()) return false;
        const auto h = parts[6].v;
        for (int j = 0; j < 2; ++j) {
            auto component = [values,j](int k) -> Number & {
                return j ? values[k].im : values[k].re;
            };
            fmpz_mul_2exp(lhs.v, parts[j].v, q);
            fmpz_fdiv_q(lhs.v, lhs.v, h);
            if (!lhs.emit(component(0))) return false;
            // floor(floor(x)/2) = floor(x/2) also for negative lambda.
            fmpz_mul_2exp(lhs.v, parts[2+j].v, q);
            fmpz_fdiv_q(lhs.v, lhs.v, h);
            fmpz_fdiv_q_2exp(rhs.v, lhs.v, 1);
            if (!rhs.emit(component(1)) || !lhs.emit(component(3))) return false;
            // Negate before dividing to get the floor of -mu/4.
            fmpz_mul_2exp(lhs.v, parts[4+j].v, q-2);
            fmpz_neg(lhs.v, lhs.v);
            fmpz_fdiv_q(lhs.v, lhs.v, h);
            if (!lhs.emit(component(2))) return false;
        }
        return true;
    }
};

} // namespace fixed_prepare
