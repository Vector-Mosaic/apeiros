#include "native.hpp"
#include "sieve.hpp"
#include <gmp.h>
#include <bit>
#include <memory>
#include <mutex>
#include <type_traits>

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
// The codec bounds traces by the largest possible prime in the block.
// restore() still checks the actual prime sequence and every Euler factor.
struct TraceFormat {
    int32_t bound;
    unsigned bits;
    uint32_t mask;

    TraceFormat(const int32_t* traces, u64 count, u64 end, const uint8_t* packed, u64 size) {
        if (end < 3 || end > limit || count > (1U << 24))
            throw std::invalid_argument("invalid trace checkpoint shape");
        bound = int32_t(isqrt(4*(end-1)));
        bits = std::bit_width(uint32_t(bound)) + 1;
        mask = (1U << bits) - 1;
        if (size != (count*bits + 7)/8)
            throw std::invalid_argument("invalid packed trace length");
        const auto t = reinterpret_cast<std::uintptr_t>(traces);
        const auto b = reinterpret_cast<std::uintptr_t>(packed);
        if (count && (!t || !b || t%alignof(int32_t) ||
                      (t <= b ? b-t < count*sizeof(int32_t) : t-b < size)))
            throw std::invalid_argument("invalid packed trace buffers");
    }

    int32_t checked(int32_t value) const {
        if (value < -bound || value > bound)
            throw std::invalid_argument("trace outside block Hasse bound");
        return value;
    }
    uint32_t encode(int32_t value) const { return uint32_t(checked(value)) & mask; }
    int32_t decode(uint32_t word) const {
        const uint32_t sign = 1U << (bits-1);
        return checked(int32_t((word & mask) ^ sign) - int32_t(sign));
    }
};
}  // namespace

// Width 20 occurs above 2^34. Two values then occupy five whole bytes.
// The general loop carries fewer than eight bits into each iteration.
// A failure invalidates the entire caller-owned output.
extern "C" i64 eight_pack_traces(const int32_t* traces, u64 count, u64 end,
                                  uint8_t* packed, u64 size) {
    return protect([&]() -> i64 {
        const TraceFormat f(traces,count,end,packed,size);
        u64 i = 0, pos = 0;
        if (f.bits == 20) {
            for (; i+1<count; i+=2) {
                const u64 pair = f.encode(traces[i]) | (u64(f.encode(traces[i+1]))<<20);
                for (unsigned k=0; k<5; ++k) packed[pos++] = uint8_t(pair>>(8*k));
            }
        }
        uint32_t word = 0;
        unsigned used = 0;
        for (; i<count; ++i) {
            word |= f.encode(traces[i]) << used;
            used += f.bits;
            while (used >= 8) {
                packed[pos++] = uint8_t(word);
                word >>= 8;
                used -= 8;
            }
        }
        if (used) packed[pos] = uint8_t(word);
        return count;
    });
}

extern "C" i64 eight_unpack_traces(const uint8_t* packed, u64 size, u64 end,
                                    int32_t* traces, u64 count) {
    return protect([&]() -> i64 {
        const TraceFormat f(traces,count,end,packed,size);
        const unsigned tail = (count*f.bits)%8;
        if (tail && (packed[size-1] >> tail))
            throw std::invalid_argument("invalid packed trace padding");
        u64 i = 0, pos = 0;
        if (f.bits == 20) {
            for (; i+1<count; i+=2) {
                u64 pair = 0;
                for (unsigned k=0; k<5; ++k) pair |= u64(packed[pos++]) << (8*k);
                traces[i] = f.decode(uint32_t(pair));
                traces[i+1] = f.decode(uint32_t(pair>>20));
            }
        }
        uint32_t word = 0;
        unsigned used = 0;
        for (; i<count; ++i) {
            while (used < f.bits) {
                word |= uint32_t(packed[pos++]) << used;
                used += 8;
            }
            traces[i] = f.decode(word);
            word >>= f.bits;
            used -= f.bits;
        }
        return count;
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

#include "packed.hpp"
#include "residual.hpp"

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

extern "C" i64 eight_packed_create(u64 p, u64 span, PackedTable** out) {
    return protect([&]() -> i64 {
        *out = new PackedTable(p, span);
        return 0;
    });
}

extern "C" i64 eight_packed_drop(PackedTable* table) {
    delete table;
    return 0;
}

extern "C" i64 eight_packed_install(PackedTable* table, const int32_t* src, u64 size,
                                     const u64* bad, u64 bad_count, u64 lo, u64 end) {
    return protect([&] { return table->install(src, size, bad, bad_count, lo, end); });
}

extern "C" i64 eight_view_create(const PackedTable* source, u64 p, u64 span,
                                  const u64* exceptions, u64 count, PackedView** out) {
    return protect([&]() -> i64 {
        *out = new PackedView(source, p, span, exceptions, count);
        return 0;
    });
}

extern "C" i64 eight_view_drop(PackedView* table) {
    delete table;
    return 0;
}

extern "C" i64 eight_view_install(PackedView* table, const int32_t* src, u64 size,
                                   const u64* bad, u64 bad_count, u64 lo, u64 end) {
    return protect([&] { return table->install(src, size, bad, bad_count, lo, end); });
}

namespace {

// One entry per odd prime up to sqrt(end-1), captured from this invocation's
// trace index. Only the position of the next multiple changes between tiles.
struct OddFactor {
    u64 inverse, largest_quotient;
    uint32_t p, next;
    int32_t ap, euler;

    OddFactor(u64 prime, u64 lo, int32_t code)
        : inverse(0 - inverse_neg(prime)), largest_quotient(~u64{0}/prime),
          p(prime), ap(decoded(code)), euler(code & ramified ? 0 : int32_t(prime)) {
        // M=2^64. For odd p, largest_quotient=(M-r)/p with 0<r<p.
        // Since lo*r < 2^36*2^18 < M, the high half of lo*largest_quotient
        // is exactly floor((lo-1)/p), including when p divides lo.
        const u64 before = u128(lo)*largest_quotient >> 64;
        next = (before+1)*prime - lo;
    }

    void strip(u64* residual, i64* output, u64 size) {
        u64 i = next;
        for (; i < size; i += p) {
            // A multiple of p remains divisible after removing smaller
            // primes. For each additional division q=r*p^-1 mod M is an
            // exact quotient iff q*p fits in one word. In that case
            // q*p == r over the integers.
            u64 r = residual[i]*inverse;
            i64 prev = 1, value = ap;
            for (u64 q = r*inverse; q <= largest_quotient; q = r*inverse) {
                r = q;
                const i64 raised = ap*value - euler*prev;
                prev = value;
                value = raised;
            }
            residual[i] = r;
            output[i] *= value;
        }
        next = i-size;  // In [0,p), even on a tile containing no multiple.
    }
};
static_assert(sizeof(OddFactor) == 32);

struct MomentSink {
    int degree;
    uint8_t* records;
    u64 capacity;
    u64 stride = bytes(degree);
    u64 rows = 0;

    void append(const i64* values, u64 base, u64 end) {
        if (!records) throw std::runtime_error("moment result too small");
        const u64 count = moment_records(values, base, end, degree, records, capacity);
        rows += count;
        capacity -= count*stride;
        records += count*stride;
    }
};

template<class Get>
i64 generate(Get get, u64 P, u64 lo, u64 end, i64* output, MomentSink* sink = nullptr,
             const PackedTable* packed = nullptr) {
    check_range(lo, end);
    if (P >= limit || (P + 1) * u128(P + 1) < end)
        throw std::invalid_argument("incomplete cofactor sieve");
    const u64 size = end-lo;
    const u64 root = isqrt(end-1);
    PackedResidual cursor(packed, size, root);
    const auto& primes = small_primes();
    auto first = primes.begin();
    const auto last = std::upper_bound(first, primes.end(), root);

    // a_{p^k}=a_p a_{p^{k-1}} - e a_{p^{k-2}}, with e=0 at a bad
    // prime and e=p otherwise. Compute all powers of two once and fuse
    // stripping them with initialization. For end<=4 keep 2 as a residual.
    i64 twos[std::bit_width(limit-1)]{1};
    if (first != last) {
        const int32_t code = get(*first++);
        twos[1] = decoded(code);
        const i64 euler = code & ramified ? 0 : 2;
        const int bits = std::bit_width(end-1);
        for (int k = 2; k < bits; ++k)
            twos[k] = twos[1]*twos[k-1] - euler*twos[k-2];
    }

    // Short calls consume factors directly. On large calls a rolling sieve
    // trades part of the residual storage for cache-local coefficient updates.
    // For fused calls allocate just one tile of coefficients and one of
    // residuals. Their combined allocation plus the optional factor array
    // is <= min(16*size, 16*32768 + 32*22999) bytes for end <= 2^36.
    // An active packed cursor adds 4*(root+1) bytes once for the whole call.
    constexpr u64 tile = max_bin_width;
    const size_t count = last-first;
    const bool segmented = size > tile + count*sizeof(OddFactor)/sizeof(u64);
    const u64 span = segmented || sink ? std::min(tile, size) : size;
    auto residual = std::make_unique_for_overwrite<u64[]>(span);
    std::unique_ptr<i64[]> scratch;
    if (sink) scratch = std::make_unique_for_overwrite<i64[]>(span);
    std::vector<OddFactor> factors;
    if (segmented) {
        factors.reserve(count);
        for (auto it = first; it != last; ++it)
            factors.emplace_back(*it, lo, get(*it));
    }
    for (u64 base = lo; base < end;) {
        u64 length = std::min(span, end-base);
        if (sink && length < end-base) {
            // Carry factor offsets across tiles, never moment offsets. Stop
            // before a bin that would cross the tile, preserving t=0 at
            // every original bin start. At least one bin fits since the
            // non-final tile has room for the maximum possible width.
            u64 whole = 0;
            while (whole < length) {
                const u64 step = width(base+whole);
                if (step > length-whole) break;
                whole += step;
            }
            length = whole;
        }
        i64* values = sink ? scratch.get() : output + (base-lo);
        for (u64 i = 0; i < length; ++i) {
            const u64 n = base+i;
            const int k = end > 4 ? std::countr_zero(n) : 0;
            residual[i] = n >> k;
            values[i] = twos[k];
        }
        if (segmented) {
            for (auto& factor : factors) factor.strip(residual.get(), values, length);
        } else {
            for (auto it = first; it != last; ++it)
                OddFactor(*it, base, get(*it)).strip(residual.get(), values, length);
        }
        // For fixed k, n=k*r visits consecutive primes r>root up to P.
        // Even a zero a_k must consume its rank and check coverage.
        for (u64 i = 0; i < length; ++i) {
            const u64 r = residual[i];
            if (r > P) values[i] = 0;
            else if (r > 1)
                values[i] *= decoded(cursor.active() ? cursor.get(base+i, r) : get(r));
            // Hasse + multiplicativity gives d(n) sqrt(n) <= 2n.
            if (std::abs(values[i]) > 2 * i64(base+i))
                throw std::runtime_error("coefficient exceeded divisor bound");
        }
        if (sink) sink->append(values, base, base+length);
        base += length;
    }
    return sink ? sink->rows : size;
}

template<class Table>
i64 indexed_fused(const Table* table, u64 lo, u64 end, int degree,
                  uint8_t* records, u64 capacity) {
    return protect([&]() -> i64 {
        MomentSink sink{degree, records, capacity};
        auto get = [&](u64 p) { return table->get(p); };
        if constexpr (std::is_same_v<Table, PackedTable>)
            return generate(get, table->bound, lo, end, nullptr, &sink, table);
        else
            return generate(get, table->bound, lo, end, nullptr, &sink);
    });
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

extern "C" i64 eight_packed_coefficients(
    const PackedTable *table, u64 lo, u64 end, i64 *output) {
    return protect([&]() -> i64 {
        return generate([&](u64 p) { return table->get(p); }, table->bound, lo, end, output);
    });
}

extern "C" i64 eight_view_coefficients(
    const PackedView *table, u64 lo, u64 end, i64 *output) {
    return protect([&]() -> i64 {
        return generate([&](u64 p) { return table->get(p); }, table->bound, lo, end, output);
    });
}

extern "C" i64 eight_fused(
    const int32_t* lookup, u64 length, u64 P, u64 lo, u64 end, int degree,
    uint8_t* records, u64 capacity) {
    return protect([&]() -> i64 {
        if (position(P) >= length) throw std::invalid_argument("short coefficient index");
        MomentSink sink{degree, records, capacity};
        return generate([&](u64 p) { return lookup[position(p)]; },
                        P, lo, end, nullptr, &sink);
    });
}

extern "C" i64 eight_sparse_fused(
    const SparseTable* table, u64 lo, u64 end, int degree, uint8_t* records, u64 capacity) {
    return indexed_fused(table, lo, end, degree, records, capacity);
}

extern "C" i64 eight_packed_fused(
    const PackedTable* table, u64 lo, u64 end, int degree, uint8_t* records, u64 capacity) {
    return indexed_fused(table, lo, end, degree, records, capacity);
}

extern "C" i64 eight_view_fused(
    const PackedView* table, u64 lo, u64 end, int degree, uint8_t* records, u64 capacity) {
    return indexed_fused(table, lo, end, degree, records, capacity);
}

extern "C" i64 eight_count(u64 lo, u64 end) {
    return protect([&]() -> i64 {
        u64 result = 0;
        primes(lo, end, [&](u64) { ++result; });
        return result;
    });
}
