#pragma once

#include "native.hpp"

namespace eight {
inline const std::vector<uint32_t>& small_primes() {
    static const auto table = [] {
        std::vector<uint32_t> primes;
        std::vector<uint8_t> sieve(1 << 18);
        for (u64 i = 2; i < sieve.size(); ++i) {
            if (sieve[i]) continue;
            primes.push_back(i);
            for (u64 j = i*i; j < sieve.size(); j += i) sieve[j] = 1;
        }
        return primes;
    }();
    return table;
}

// Prime label positions are regenerated from the half-open interval at
// restore. Only the ordered signed traces need to be written to storage.
template<typename Fn>
void primes(u64 lo, u64 end, Fn fn) {
    check_range(lo, end);
    if (lo <= 2 && 2 < end) fn(2);
    const u64 first = std::max<u64>(3, lo | 1);
    if (first >= end) return;
    std::vector<uint8_t> composite((end - first + 1) / 2);
    for (u64 p : small_primes()) {
        if (p == 2) continue;
        if (p*p >= end) break;
        u64 start = std::max(p*p, (first + p - 1) / p * p);
        if ((start & 1) == 0) start += p;
        for (u64 j = (start - first)/2; j < composite.size(); j += p) composite[j] = 1;
    }
    for (size_t i = 0; i < composite.size(); ++i)
        if (!composite[i]) fn(first + 2*i);
}

}  // namespace eight
