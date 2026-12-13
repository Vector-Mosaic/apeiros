#pragma once

#include "hasse.hpp"
#include <limits>
#include <span>

namespace eight {
constexpr int trace_bias = 1 << 20;
constexpr int ramified = 1 << 22;

extern thread_local std::string latest_error;

template<typename Callback>
inline i64 protect(Callback fn) noexcept {
    try {
        return fn();
    } catch (const std::exception& e) {
        latest_error = e.what();
    } catch (...) {
        latest_error = "unexpected native failure";
    }
    return -1;
}

// For the signed stream, one raw record per bin, no implicit padding.
// Degree d stores M_0...M_d, followed by the 64-bit absolute mass.
inline size_t bytes(int degree) {
    if (degree == 3) return 4 * 16 + 8;
    if (degree == 8) return 9 * 24 + 8;
    throw std::runtime_error("unsupported moment degree");
}

constexpr u64 max_bin_width = 1 << 15;

inline u64 width(u64 base) {
    return std::clamp<u64>(base / 32768, 1, max_bin_width);
}

// Append one or more whole bins of a checked range. Only the final bin
// of the caller's block may be clipped. Capacity is in bytes, return in bins.
u64 moment_records(const i64* coefficients, u64 lo, u64 end, int degree,
                   uint8_t* records, u64 capacity);

inline void check_range(u64 lo, u64 end) {
    if (!lo || lo >= end || end > limit || end - lo > (1U << 24))
        throw std::invalid_argument("invalid block range");
}

inline int32_t decoded(int32_t code) {
    int32_t ap = (code & ~ramified) - trace_bias;
    if (std::abs(i64(ap)) >= trace_bias)
        throw std::runtime_error("missing or invalid prime trace");
    return ap;
}

inline size_t position(u64 prime) { return prime == 2 ? 0 : (prime >> 1); }

}  // namespace eight
