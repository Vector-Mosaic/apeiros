// Staging Cartesian jets. A worker owns all mutable FLINT scratch and can
// process successive rows with different chart polynomials and coordinates.
#pragma once

#include <array>
#include <bit>
#include <cstdint>
#include <cstring>

#include <flint/acb.h>
#include <flint/acb_poly.h>
#include <flint/arf.h>
#include <flint/fmpz.h>

namespace jet_transport {

struct Worker {
private:
    static constexpr slong prec = 320;
    static constexpr int terms = 180, count = 106;
    static_assert(sizeof(slong) == 8 && std::endian::native == std::endian::little);

    struct Integer {
        fmpz_t v;
        Integer() { fmpz_init(v); }
        Integer(const Integer &) = delete;
        ~Integer() { fmpz_clear(v); }

        void read(const unsigned char *data) {
            slong high;
            std::memcpy(&high, data + 56, 8);
            fmpz_set_si(v, high);
            for (int j = 48; j >= 0; j -= 8) {
                ulong low;
                std::memcpy(&low, data + j, 8);
                fmpz_mul_2exp(v, v, 64);
                fmpz_add_ui(v, v, low);
            }
        }
    };

    std::array<Integer, 7> coordinates;
    Integer lhs, rhs, temp, square;
    acb_ptr exponential = _acb_vec_init(terms);
    acb_ptr shifted = _acb_vec_init(terms);
    acb_ptr input = _acb_vec_init(count);
    acb_ptr transformed = _acb_vec_init(count);
    acb_ptr point = _acb_vec_init(5);
    arb_ptr inverse = _arb_vec_init(count);
    arb_ptr factorial = _arb_vec_init(count);
    arb_t real, diff, error, limit;
    arf_t endpoint;

    void norm_squared(int i) {
        fmpz_mul(lhs.v, coordinates[i].v, coordinates[i].v);
        fmpz_addmul(lhs.v, coordinates[i+1].v, coordinates[i+1].v);
    }

    bool geometry(const unsigned char *data) {
        // Common positive denominator h. Check the exact rational constraints
        // before converting any of the six numerators to a ball.
        for (int i = 0; i < 7; ++i) coordinates[i].read(data + i*64);
        const auto h = coordinates[6].v;
        if (fmpz_sgn(h) <= 0) return false;
        fmpz_mul(square.v, h, h);
        norm_squared(0);
        fmpz_mul_ui(lhs.v, lhs.v, 81);
        fmpz_mul_ui(rhs.v, square.v, 2);
        if (fmpz_cmp(lhs.v, rhs.v) > 0) return false;
        norm_squared(2);
        fmpz_mul_ui(lhs.v, lhs.v, 81);
        fmpz_mul_ui(rhs.v, square.v, 100);
        if (!fmpz_sgn(lhs.v) || fmpz_cmp(lhs.v, rhs.v) > 0) return false;
        norm_squared(4);
        if (fmpz_cmp(lhs.v, square.v) > 0) return false;
        // mu = Im(D)/D implies Im(mu) = -|mu|^2. The common height
        // ratio gives lambda = (1 + Im(beta)) (1 - 2i mu).
        fmpz_addmul(lhs.v, h, coordinates[5].v);
        if (fmpz_sgn(lhs.v)) return false;
        fmpz_add(temp.v, h, coordinates[1].v);
        fmpz_mul_ui(rhs.v, coordinates[5].v, 2);
        fmpz_add(rhs.v, rhs.v, h);
        fmpz_mul(rhs.v, rhs.v, temp.v);
        fmpz_mul(lhs.v, h, coordinates[2].v);
        if (!fmpz_equal(lhs.v, rhs.v)) return false;
        fmpz_mul_ui(rhs.v, coordinates[4].v, 2);
        fmpz_mul(rhs.v, rhs.v, temp.v);
        fmpz_addmul(rhs.v, h, coordinates[3].v);
        if (fmpz_sgn(rhs.v)) return false;

        arb_set_fmpz(real, h);
        arb_inv(real, real, prec);
        for (int i = 0; i < 6; ++i) {
            auto part = i%2 ? acb_imagref(point+i/2) : acb_realref(point+i/2);
            arb_set_fmpz(part, coordinates[i].v);
            arb_mul(part, part, real, prec);
        }
        return true;
    }

    void series(acb_srcptr z, int n) {
        acb_one(exponential);
        for (int j = 1; j < n; ++j) {
            acb_mul(exponential+j, exponential+j-1, z, prec);
            acb_div_ui(exponential+j, exponential+j, j, prec);
        }
    }

    // Write a checked integer using low words of successive floor quotients.
    // For negatives this is the 192-bit two's-complement representation.
    void emit(unsigned char *dest) {
        for (int j = 0; j < 24; j += 8) {
            fmpz_abs(rhs.v, lhs.v);
            ulong word = fmpz_get_ui(rhs.v);
            if (fmpz_sgn(lhs.v) < 0) word = -word;
            std::memcpy(dest+j, &word, 8);
            if (j != 16) fmpz_fdiv_q_2exp(lhs.v, lhs.v, 64);
        }
    }

    bool digit(unsigned char *dest, const arb_t x, int j) {
        arb_mul_2exp_si(diff, x, 144 - 2*j);
        // floor(mid + 1/2) including signed half ties. Do the offset in
        // integers so no tiny value is lost by adding it to 1/2 at 320 bits.
        arf_mul_2exp_si(endpoint, arb_midref(diff), 1);
        arf_get_fmpz(lhs.v, endpoint, ARF_RND_FLOOR);
        fmpz_add_ui(lhs.v, lhs.v, 1);
        fmpz_fdiv_q_2exp(lhs.v, lhs.v, 1);
        if (fmpz_bits(lhs.v) > 174) return false;
        arb_sub_fmpz(diff, diff, lhs.v, prec);
        arb_abs(diff, diff);
        arb_add(error, error, diff, prec);
        emit(dest);
        return true;
    }

public:
    Worker() {
        arb_init(real);
        arb_init(diff);
        arb_init(error);
        arb_init(limit);
        arf_init(endpoint);
        arb_one(inverse);
        arb_one(factorial);
        for (int j = 1; j < count; ++j) {
            // 1/(j! (j+1)!) and (j+1)! in enclosing arithmetic.
            arb_div_ui(inverse+j, inverse+j-1, j*(j+1), prec);
            arb_mul_ui(factorial+j, factorial+j-1, j+1, prec);
        }
    }

    Worker(const Worker &) = delete;
    Worker &operator=(const Worker &) = delete;
    ~Worker() {
        _acb_vec_clear(exponential, terms);
        _acb_vec_clear(shifted, terms);
        _acb_vec_clear(input, count);
        _acb_vec_clear(transformed, count);
        _acb_vec_clear(point, 5);
        _arb_vec_clear(inverse, count);
        _arb_vec_clear(factorial, count);
        arb_clear(real);
        arb_clear(diff);
        arb_clear(error);
        arb_clear(limit);
        arf_clear(endpoint);
    }

    bool apply(const unsigned char *coords, acb_srcptr chart, unsigned char *out) {
        if (!coords || !chart || !out || !geometry(coords)) return false;
        for (int j = 0; j < terms; ++j)
            if (!acb_is_finite(chart+j)) return false;
        auto beta = point, lambda = point+1, mu = point+2;
        auto power = point+3, value = point+4;

        // chart[179-j] = j! H_j. The reversed convolution with exp(beta t)
        // gives j! times the shifted coefficient [s^j] H(beta+s).
        acb_srcptr shift = chart;
        if (!acb_is_zero(beta)) {
            series(beta, terms);
            _acb_poly_mullow(shifted, chart, terms, exponential, terms, terms, prec);
            shift = shifted;
        }
        acb_one(power);
        for (int j = 0; j < count; ++j) {
            acb_mul(input+j, shift+(terms-1-j), power, prec);
            acb_mul_arb(input+j, input+j, inverse+j, prec);
            acb_mul(power, power, lambda, prec);
        }

        // Multiply by exp(-mu t) and rescale by lambda (l+1)! to obtain
        // [s^l] lambda H(beta + lambda s/(1+mu s)) / (1+mu s)^2.
        acb_srcptr product = input;
        if (!acb_is_zero(mu)) {
            acb_neg(mu, mu);
            series(mu, count);
            _acb_poly_mullow(transformed, input, count, exponential, count, count, prec);
            product = transformed;
        }

        arb_zero(error);
        arb_set_ui(limit, 2*90*90*90);
        for (int j = 0; j < count; ++j) {
            acb_mul(value, product+j, lambda, prec);
            acb_mul_arb(value, value, factorial+j, prec);
            if (!acb_is_finite(value)) return false;
            acb_abs(real, value, prec);
            if (!arb_lt(real, limit)) return false;
            arb_mul_2exp_si(limit, limit, 1);
            if (!digit(out+48*j, acb_realref(value), j) ||
                !digit(out+48*j+24, acb_imagref(value), j)) return false;
        }

        // Arithmetic and Q144 rounding only. The caller separately charges
        // the analytic model once per occurrence and the actual Taylor tail.
        arb_mul_2exp_si(error, error, 192-144);
        if (!arb_is_finite(error)) return false;
        arb_get_ubound_arf(endpoint, error, prec);
        arf_get_fmpz(lhs.v, endpoint, ARF_RND_CEIL);
        if (fmpz_sgn(lhs.v) < 0 || fmpz_bits(lhs.v) > 82) return false;
        emit(out+count*48);
        return true;
    }
};

} // namespace jet_transport
