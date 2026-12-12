#include "native.hpp"
#include <bit>

using namespace eight;
static_assert(std::endian::native == std::endian::little);

namespace {

// Raw little-endian two's-complement limbs. The caller bounds n < 2^36
// and |a_n| <= 2 n. Even degree eight needs <172 magnitude bits per bin
// (37 + 15*8 + 15), so a signed 192-bit result never wraps.
struct Wide {
    u64 low, middle, high;
    void accumulate(i64 coefficient, u128 power) {
        const u64 magnitude = std::abs(coefficient);
        const u128 t0 = magnitude * u128(u64(power));
        const u128 t1 = magnitude * (power >> 64) + (t0 >> 64);
        const u64 neg = u64(0) - (coefficient < 0);
        const u128 l = u128(u64(t0) ^ neg) + low + (neg & 1);
        const u128 m = u128(u64(t1) ^ neg) + middle + (l >> 64);
        low = u64(l);
        middle = u64(m);
        high += (u64(t1 >> 64) ^ neg) + (m >> 64);
    }
};
static_assert(sizeof(Wide) == 24);

template<int Degree>
u64 moments(const i64* coefficients, u64 lo, u64 end, uint8_t* records, u64 capacity) {
    constexpr int bytes_per_sum = Degree == 3 ? 16 : 24;
    constexpr int stride = (Degree + 1) * bytes_per_sum + 8;
    u64 count = 0;
    for (u64 base = lo; base < end;) {
        if (count >= capacity / stride) throw std::runtime_error("moment result too small");
        const i64* values = coefficients + (base - lo);
        const u64 length = std::min(width(base), end - base);
        u64 mass = 0;
        if constexpr (Degree == 3) {
            i128 sums[4]{};
            for (u64 t = 0; t < length; ++t) {
                const i64 a = values[t];
                if (a < -2*i64(base+t) || a > 2*i64(base+t))
                    throw std::runtime_error("invalid signed coefficient");
                mass += std::abs(a);
                sums[0] += a;
                sums[1] += i128(a)*t;
                sums[2] += i128(a)*(t*t);
                sums[3] += i128(a)*(t*t*t);
            }
            std::memcpy(records, sums, sizeof(sums));
        } else {
            Wide sums[9]{};
            for (u64 t = 0; t < length; ++t) {
                i64 a = values[t];
                if (a < -2*i64(base+t) || a > 2*i64(base+t))
                    throw std::runtime_error("invalid signed coefficient");
                mass += std::abs(a);
                u128 power = 1;
                for (auto& sum : sums) {
                    sum.accumulate(a, power);
                    power *= t;
                }
            }
            std::memcpy(records, sums, sizeof(sums));
        }
        std::memcpy(records + stride - 8, &mass, sizeof(mass));
        records += stride;
        base += length;
        ++count;
    }
    return count;
}

}  // namespace

extern "C" i64 eight_moments(const i64 *coefficients, u64 lo, u64 end,
                             int degree, uint8_t* records, u64 capacity) {
    return protect([&]() -> i64 {
        check_range(lo, end);
        bytes(degree);
        return degree == 3 ? moments<3>(coefficients, lo, end, records, capacity)
                           : moments<8>(coefficients, lo, end, records, capacity);
    });
}
