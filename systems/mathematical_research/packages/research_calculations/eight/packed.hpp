#pragma once

// Included beside SparseTable in prime.cpp. Both restore the exact same
// ascending int32 trace stream. All indexing state is local to this run.
struct PackedWheel {
    static constexpr u64 period = 2*3*5*7*11;
    static constexpr u64 units = 480;
    static constexpr uint16_t excluded = 1 << 15;
    std::array<uint16_t, period> prefix{};

    constexpr PackedWheel() {
        uint16_t n = 0;
        for (u64 i = 0; i < period; ++i) {
            const bool unit = i%2 && i%3 && i%5 && i%7 && i%11;
            prefix[i] = unit ? n++ : (n | excluded);
        }
    }

    // Number of candidates in [2, n), where n >= 2. Drop residue 1 of
    // the very first period and add each wheel prime exactly once.
    constexpr u64 before(u64 n) const {
        return (n/period)*units + (prefix[n%period] & (excluded-1)) - 1
             + (n>2) + (n>3) + (n>5) + (n>7) + (n>11);
    }

    constexpr u64 slot(u64 p) const {
        const uint16_t r = prefix[p%period];
        if (r < excluded) return (p/period)*units + r + 4;
        switch (p) {
            case 2: return 0;
            case 3: return 1;
            case 5: return 2;
            case 7: return 3;
            case 11: return 4;
            default: throw std::runtime_error("missing packed prime");
        }
    }
};
constexpr PackedWheel packed_wheel;
static_assert(packed_wheel.before(2310) == 484 && packed_wheel.slot(2311) == 484);

struct PackedBlock {
    // Each group of 256 candidates uses a header and four bit masks.
    // Header low half = primes in earlier groups. Its high four bytes
    // count earlier primes *within* the group before each of its masks.
    // The 21-bit values follow the groups, three in each 64-bit word.
    std::unique_ptr<u64[]> data;
    u64 first = 0;
    uint32_t values = 0, count = 0;

    // For p < 2^36 the Hasse inequality implies |a_p| < 2^19. Recenter
    // at 2^19 in the low 20 bits and preserve the bad-prime flag in bit 20.
    static_assert(limit <= (u64{1} << 36) && trace_bias == 1 << 20 && ramified == 1 << 22);
    static u64 pack(int32_t code) {
        return u64((code & ~ramified) - trace_bias/2) | ((code & ramified) >> 2);
    }
    static int32_t unpack(u64 x) {
        return (int32_t(x & (trace_bias-1)) + trace_bias/2) | int32_t((x & trace_bias) << 2);
    }

    void put(u64 p, int32_t code) {
        const u64 bit = packed_wheel.slot(p) - first;
        data[5*(bit>>8) + 1 + ((bit>>6)&3)] |= u64{1} << (bit&63);
        const uint32_t i = count++;
        data[values + i/3] |= pack(code) << (21*(i%3));
    }

    void finish() {
        uint32_t rank = 0;
        for (uint32_t i = 0; i < values; i += 5) {
            u64 header = rank;
            unsigned inside = 0;
            for (unsigned k = 0; k < 4; ++k) {
                header |= u64(inside) << (32 + 8*k);
                inside += std::popcount(data[i+1+k]);
            }
            data[i] = header;
            rank += inside;
        }
        if (rank != count) throw std::runtime_error("invalid packed index rank");
    }

    uint32_t index_of(u64 p) const {
        if (!data) throw std::runtime_error("missing packed block");
        const u64 bit = packed_wheel.slot(p) - first;
        const u64* group = data.get() + 5*(bit>>8);
        const unsigned k = (bit>>6)&3;
        const u64 mask = u64{1} << (bit&63);
        const u64 header = group[0], bits = group[1+k];
        const uint32_t index = uint32_t(header) + uint8_t(header >> (32 + 8*k))
                             + std::popcount(bits & (mask-1));
        if (!(bits & mask) || index >= count) throw std::runtime_error("missing packed prime");
        return index;
    }

    int32_t code_at(uint32_t index) const {
        return unpack(data[values + index/3] >> (21*(index%3)));
    }

    int32_t get(u64 p) const { return code_at(index_of(p)); }
};
static_assert(sizeof(PackedBlock) == 24);

struct PackedTable {
    const u64 bound, span;
    const int shift;
    std::vector<PackedBlock> blocks;
    std::mutex writer;

    static u64 directory_size(u64 p, u64 step) {
        if (p < 3 || p >= limit || !step || step > (1U << 24))
            throw std::invalid_argument("invalid packed shape");
        return 1 + (p-2)/step;
    }

    PackedTable(u64 p, u64 step)
        : bound(p), span(step), shift(std::has_single_bit(step) ? std::countr_zero(step) : -1),
          blocks(directory_size(p, step)) {}

    u64 block(u64 p) const {
        return shift >= 0 ? ((p-2) >> shift) : ((p-2)/span);
    }

    i64 install(const int32_t* src, u64 size, const u64* bad, u64 bad_count, u64 lo, u64 end) {
        check_range(lo, end);
        if (lo < 2 || lo > bound || (lo-2)%span || end != std::min(bound+1, lo+span))
            throw std::invalid_argument("unaligned packed block");
        PackedBlock part;
        part.first = packed_wheel.before(lo);
        const u64 candidates = packed_wheel.before(end) - part.first;
        if (size > candidates) throw std::runtime_error("invalid trace stream length");
        // An empty slice retains a group so a repeated empty installation
        // is distinguishable from the first. No earlier block is required.
        part.values = 5*std::max<u64>(1, (candidates+255)/256);
        part.data = std::make_unique<u64[]>(part.values + (size+2)/3);
        restore(src, size, bad, bad_count, lo, end, [&](u64 p, int32_t code) {
            part.put(p, code);
        });
        part.finish();
        std::lock_guard lock(writer);
        PackedBlock& dest = blocks[block(lo)];
        if (dest.data) throw std::runtime_error("duplicate packed block");
        dest = std::move(part);
        return size;
    }

    int32_t get(u64 p) const {
        if (p < 2 || p > bound) throw std::runtime_error("prime outside packed index");
        return blocks[block(p)].get(p);
    }
};

// A view stores the signs of the target traces relative to one immutable
// PackedTable. The caller proves the model relation and authenticates each
// physical trace stream. The checks here establish lossless storage.
struct PackedViewBlock {
    std::unique_ptr<u64[]> data;
    uint32_t count = 0, exceptions = 0;

    static u64 words(u64 size) { return std::max<u64>(1, (size+63)/64); }

    int32_t get(const PackedBlock& source, u64 p) const {
        if (!data) throw std::runtime_error("missing packed view block");
        const uint32_t i = source.index_of(p);
        if (i >= count) throw std::runtime_error("missing packed view prime");
        const u64 bit = u64{1} << (i&63);
        if (exceptions) {
            // Only blocks containing exceptions have a filter. Collisions
            // modulo 64 still require an exact rank match.
            const u64* filter = data.get() + words(count);
            if (*filter & bit) {
                const u64* end = filter + 1 + exceptions;
                const u64* at = std::lower_bound(filter+1, end, u64(i)<<32);
                if (at != end && (*at>>32) == i) return int32_t(uint32_t(*at));
            }
        }
        const int32_t code = source.code_at(i);
        return data[i>>6] & bit ? 2*trace_bias - code : code;
    }
};
static_assert(sizeof(PackedViewBlock) == 16);

struct PackedView {
    const PackedTable* source;
    const u64 bound, span;
    std::vector<u64> special;
    std::vector<PackedViewBlock> blocks;
    std::mutex writer;

    PackedView(const PackedTable* donor, u64 p, u64 step, const u64* exceptional, u64 n)
        : source(donor), bound(p), span(step) {
        if (!source || p > source->bound || step != source->span)
            throw std::invalid_argument("incompatible packed view source");
        const u64 length = PackedTable::directory_size(p, step);
        if (!exceptional || n < 2 || exceptional[0] != 2 || exceptional[1] != 3)
            throw std::invalid_argument("missing packed view exceptions");
        for (u64 i = 1; i < n; ++i)
            if (exceptional[i-1] >= exceptional[i])
                throw std::invalid_argument("unordered packed view exceptions");
        special.assign(exceptional, exceptional+n);
        blocks.resize(length);
    }

    i64 install(const int32_t* src, u64 size, const u64* bad, u64 bad_count, u64 lo, u64 end) {
        check_range(lo, end);
        if (lo < 2 || lo > bound || (lo-2)%span || end != std::min(bound+1, lo+span))
            throw std::invalid_argument("unaligned packed view block");
        const u64 id = source->block(lo);
        const PackedBlock& donor = source->blocks[id];
        if (!donor.data) throw std::runtime_error("missing packed source block");
        if (size > donor.count) throw std::runtime_error("invalid trace stream length");

        // A clipped final block shares its starting point and hence all
        // ranks up to its own end. No preceding block contributes to i.
        auto next = std::lower_bound(special.begin(), special.end(), lo);
        const auto stop = std::lower_bound(next, special.end(), end);
        const u64 extra = stop-next;
        if (extra > size) throw std::runtime_error("incomplete packed view exceptions");
        PackedViewBlock part;
        const u64 words = part.words(size);
        part.data = std::make_unique<u64[]>(words + (extra != 0) + extra);
        restore(src, size, bad, bad_count, lo, end, [&](u64 p, int32_t code) {
            const uint32_t i = donor.index_of(p);
            if (i != part.count++) throw std::runtime_error("misaligned packed view rank");
            const u64 bit = u64{1} << (i&63);
            const int32_t original = donor.code_at(i);
            if (next != stop && *next == p) {
                // The target's own trace and its own good/bad reduction
                // control all coefficient powers at this prime.
                part.data[words] |= bit;
                part.data[words+1+part.exceptions++] = (u64(i)<<32) | uint32_t(code);
                ++next;
            } else {
                if ((original | code) & ramified)
                    throw std::runtime_error("undeclared packed view bad prime");
                if (code != original) {
                    if (code != 2*trace_bias - original)
                        throw std::runtime_error("invalid packed view trace magnitude");
                    part.data[i>>6] |= bit;
                }
            }
        });
        if (next != stop || part.count != size)
            throw std::runtime_error("incomplete packed view coverage");
        std::lock_guard lock(writer);
        PackedViewBlock& dest = blocks[id];
        if (dest.data) throw std::runtime_error("duplicate packed view block");
        dest = std::move(part);
        return size;
    }

    int32_t get(u64 p) const {
        if (p < 2 || p > bound) throw std::runtime_error("prime outside packed view");
        const u64 id = source->block(p);
        return blocks[id].get(source->blocks[id], p);
    }
};
