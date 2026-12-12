#include "native.hpp"
#include <gmp.h>
#include <bit>
#include <memory>
#include <mutex>

using namespace eight;
thread_local std::string eight::latest_error;

extern "C" const char* eight_error() { return latest_error.c_str(); }
extern "C" int eight_has_ifma() {
#if defined(__x86_64__) && defined(EIGHT_IFMA)
    return __builtin_cpu_supports("avx512ifma") != 0;
#else
    return 0;
#endif
}

namespace {
const std::vector<uint32_t>& small_primes() {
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

struct Integer {
    mpz_t value;
    explicit Integer(const char* data) {
        mpz_init(value);
        if (mpz_set_str(value, data, 10) < 0) {
            mpz_clear(value);
            throw std::invalid_argument("invalid short equation");
        }
    }
    Integer(const Integer&) = delete;
    ~Integer() { mpz_clear(value); }
};

}  // namespace

// Exact independent prime count by sieving only the distinct quotients
// floor(n/k), sufficient since floor(floor(n/k)/p)=floor(n/(kp)).
extern "C" i64 eight_pi(u64 n) {
    return protect([&]() -> i64 {
        if (n >= limit) throw std::invalid_argument("prime count out of range");
        if (n < 2) return 0;
        const u64 root = isqrt(n);
        std::vector<u64> small(root + 1), large(root + 1);
        for (u64 i = 1; i <= root; ++i) {
            small[i] = i - 1;
            large[i] = n/i - 1;
        }
        for (u64 p = 2; p <= root; ++p) {
            if (small[p] == small[p-1]) continue;
            const u64 before = small[p-1], last = std::min(root, n/(p*p));
            for (u64 i = 1; i <= last; ++i) {
                u64 j = i*p;
                large[i] -= (j <= root ? large[j] : small[n/j]) - before;
            }
            for (u64 k = root; k >= p*p; --k) small[k] -= small[k/p] - before;
        }
        return large[1];
    });
}

extern "C" i64 eight_traces(
    const char* a, const char* b, const u64* exceptional, const int32_t* values,
    u64 exceptional_count, u64 lo, u64 end, int use_ifma, int32_t* destination,
    u64 capacity, u64* stats) {
    return protect([&]() -> i64 {
        if (use_ifma && !eight_has_ifma()) throw std::runtime_error("IFMA unavailable");
        Integer ca(a), cb(b);
        u64 next = 0, retries = 0, vectorized = 0;
        auto locate = std::lower_bound(exceptional, exceptional + exceptional_count, lo);
        Input batch[8];
        int32_t* slots[8];
        unsigned filled = 0;
        primes(lo, end, [&](u64 p) {
            if (next >= capacity) throw std::runtime_error("short trace output buffer");
            int32_t* slot = destination + next++;
            if (locate != exceptional + exceptional_count && *locate == p) {
                *slot = values[locate - exceptional];
                ++locate;
                return;
            }
            if (p <= 3) throw std::runtime_error("need direct traces at 2 and 3");
            Input in{p, mpz_fdiv_ui(ca.value, p), mpz_fdiv_ui(cb.value, p)};
            if (!use_ifma || p < 1024) {
                *slot = resolve_scalar(in, retries);
                return;
            }
            batch[filled] = in;
            slots[filled++] = slot;
            if (filled == 8) {
                int32_t result[8];
                resolve_ifma(batch, result, retries);
                for (int i = 0; i < 8; ++i) *slots[i] = result[i];
                filled = 0;
                vectorized += 8;
            }
        });
        for (unsigned k = 0; k < filled; ++k)
            *slots[k] = resolve_scalar(batch[k], retries);
        stats[0] = retries;
        stats[1] = vectorized;
        return next;
    });
}

namespace {

template<class Put>
i64 restore(const int32_t* src, u64 size, const u64* bad, u64 bad_count,
            u64 lo, u64 end, Put put) {
    u64 next = 0;
    auto locate = std::lower_bound(bad, bad + bad_count, lo);
    primes(lo, end, [&](u64 p) {
        if (next >= size) throw std::runtime_error("invalid trace stream length");
        const i64 ap = src[next++];
        if (std::abs(ap) > i64(isqrt(4*p))) throw std::runtime_error("trace outside Hasse bound");
        int32_t code = trace_bias + ap;
        if (locate != bad + bad_count && *locate == p) {
            ++locate;
            if (std::abs(ap) > 1) throw std::runtime_error("invalid bad Euler factor");
            code |= ramified;
        }
        put(p, code);
    });
    if (next != size) throw std::runtime_error("extra trace values");
    return size;
}

// One sparse block per trace checkpoint. Each bit denotes one possible
// odd prime (slot zero is 2). The per-word rank is the number of set
// bits BEFORE that word, relative to this checkpoint. Neither insertion
// nor restoring a block needs earlier blocks to have finished.
struct SparseBlock {
    std::unique_ptr<u64[]> bits;
    std::unique_ptr<uint32_t[]> rank;
    std::unique_ptr<int32_t[]> values;
    u64 count = 0;
};
static_assert(sizeof(SparseBlock) == 32);

struct SparseTable {
    const u64 bound, span;
    const int shift;
    std::vector<SparseBlock> blocks;
    std::mutex writer;

    SparseTable(u64 p, u64 step)
        : bound(p), span(step), shift(std::has_single_bit(step) ? std::countr_zero(step) : -1),
          blocks(1 + (p-2) / step) {}

    u64 block(u64 p) const {
        return shift >= 0 ? ((p-2) >> shift) : ((p-2) / span);
    }

    i64 install(const int32_t* src, u64 size, const u64* bad, u64 bad_count, u64 lo, u64 end) {
        check_range(lo, end);
        if (lo < 2 || lo > bound || (lo - 2) % span || end != std::min(bound+1, lo+span)
            || size > end-lo)
            throw std::invalid_argument("unaligned sparse block");
        const u64 words = 1 + (position(end-1) - position(lo)) / 64;
        SparseBlock part;
        part.bits = std::make_unique<u64[]>(words);
        part.rank = std::make_unique_for_overwrite<uint32_t[]>(words);
        part.values = std::make_unique_for_overwrite<int32_t[]>(size);
        restore(src, size, bad, bad_count, lo, end, [&](u64 p, int32_t code) {
            u64 bit = position(p) - position(lo);
            part.bits[bit >> 6] |= u64{1} << (bit & 63);
            part.values[part.count++] = code;
        });
        uint32_t rank = 0;
        for (u64 k = 0; k < words; ++k) {
            part.rank[k] = rank;
            rank += std::popcount(part.bits[k]);
        }
        if (rank != size) throw std::runtime_error("invalid sparse index rank");
        std::lock_guard lock(writer);
        SparseBlock& dest = blocks[block(lo)];
        if (dest.bits) throw std::runtime_error("duplicate sparse block");
        dest = std::move(part);
        return size;
    }

    int32_t get(u64 p) const {
        if (p < 2 || p > bound) throw std::runtime_error("prime outside sparse index");
        const u64 id = block(p);
        const SparseBlock& part = blocks[id];
        if (!part.bits) throw std::runtime_error("missing sparse block");
        const u64 off = position(p) - position(2 + id * span);
        const u64 word = off >> 6;
        const u64 mask = u64{1} << (off & 63);
        const u64 bits = part.bits[word];
        const u64 index = part.rank[word] + std::popcount(bits & (mask-1));
        if (!(bits & mask) || index >= part.count) throw std::runtime_error("missing sparse prime");
        return part.values[index];
    }
};

}  // namespace

extern "C" i64 eight_index(
    const int32_t* src, u64 size, const u64* bad, u64 bad_count,
    u64 lo, u64 end, int32_t *lookup, u64 length) {
    return protect([&]() -> i64 {
        return restore(src, size, bad, bad_count, lo, end, [&](u64 p, int32_t code) {
            if (position(p) >= length) throw std::runtime_error("short trace index");
            lookup[position(p)] = code;
        });
    });
}

extern "C" i64 eight_sparse_create(u64 p, u64 span, SparseTable** out) {
    return protect([&]() -> i64 {
        if (p < 3 || p >= limit || !span || span > (1U << 24))
            throw std::invalid_argument("invalid sparse shape");
        *out = new SparseTable(p, span);
        return 0;
    });
}

extern "C" i64 eight_sparse_drop(SparseTable* table) {
    delete table;
    return 0;
}

extern "C" i64 eight_sparse_install(SparseTable* table, const int32_t* src, u64 size,
                                     const u64* bad, u64 bad_count, u64 lo, u64 end) {
    return protect([&] { return table->install(src, size, bad, bad_count, lo, end); });
}

namespace {
template<class Get>
i64 generate(Get get, u64 P, u64 lo, u64 end, i64* output) {
        check_range(lo, end);
        if (P >= limit || (P + 1) * u128(P + 1) < end)
            throw std::invalid_argument("incomplete cofactor sieve");
        size_t size = end - lo;
        std::vector<u64> residual(size);
        for (size_t i = 0; i < size; ++i) residual[i] = lo + i;
        std::fill(output, output + size, 1);
        // Fully strip the small prime powers. a_{p^r}=a_p a_{p^{r-1}}
        // - p a_{p^{r-2}} at a good prime; omit the second term at bad p.
        for (u64 p : small_primes()) {
            if (p * p >= end) break;
            const int32_t code = get(p);
            const i64 ap = decoded(code);
            const i64 euler = code & ramified ? 0 : i64(p);
            for (u64 i = (p - lo % p) % p; i < size; i += p) {
                u64 r = residual[i] / p;
                i64 prev = 1, value = ap;
                while (r % p == 0) {
                    r /= p;
                    const i64 next = ap * value - euler * prev;
                    prev = value;
                    value = next;
                }
                residual[i] = r;
                output[i] *= value;
            }
        }
        for (size_t i = 0; i < size; ++i) {
            u64 r = residual[i];
            if (r > P) output[i] = 0;
            else if (r > 1) output[i] *= decoded(get(r));
            // Hasse + multiplicativity gives d(n) sqrt(n) <= 2n.
            if (std::abs(output[i]) > 2 * i64(lo + i))
                throw std::runtime_error("coefficient exceeded divisor bound");
        }
        return size;
}
}  // namespace

extern "C" i64 eight_coefficients(
    const int32_t *lookup, u64 length, u64 P, u64 lo, u64 end, i64 *output) {
    return protect([&]() -> i64 {
        if (position(P) >= length) throw std::invalid_argument("short coefficient index");
        return generate([&](u64 p) { return lookup[position(p)]; }, P, lo, end, output);
    });
}

extern "C" i64 eight_sparse_coefficients(
    const SparseTable *table, u64 lo, u64 end, i64 *output) {
    return protect([&]() -> i64 {
        return generate([&](u64 p) { return table->get(p); }, table->bound, lo, end, output);
    });
}

extern "C" i64 eight_count(u64 lo, u64 end) {
    return protect([&]() -> i64 {
        u64 result = 0;
        primes(lo, end, [&](u64) { ++result; });
        return result;
    });
}
