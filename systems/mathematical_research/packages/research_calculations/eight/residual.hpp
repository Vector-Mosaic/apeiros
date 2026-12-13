#pragma once

// Included after packed.hpp. For n = kq with q > floor(sqrt(end-1)),
// k <= floor(sqrt(end-1)) < 2^18. Thus k is determined by n/q mod 2^18.
static_assert(limit <= (u64{1} << 36));

struct ResidualMultiplier {
    // One seed per odd residue modulo 2^10.
    static constexpr auto inverse = [] {
        std::array<uint16_t, 512> result{};
        for (uint32_t i = 0; i < result.size(); ++i) {
            const uint32_t q = 2*i+1;
            uint32_t x = 1;
            for (unsigned j = 0; j < 4; ++j) x *= 2u - q*x;
            result[i] = uint16_t(x);
        }
        return result;
    }();

    // One Newton step squares the error of a 10-bit seed. All products
    // wrap modulo 2^32, preserving the low 18 bits even for 36-bit n,q.
    static constexpr uint32_t of(u64 n, u64 q) {
        const uint32_t x = inverse[(uint32_t(q)>>1) & (inverse.size()-1)];
        const uint32_t k = (uint32_t(n)*x) * (2u - uint32_t(q)*x);
        return k & ((1u << 18) - 1);
    }
};

static_assert(ResidualMultiplier::of(15ull*4294967291ull, 4294967291ull) == 15);
static_assert(ResidualMultiplier::of(4095ull*16777213ull, 16777213ull) == 4095);
static_assert(ResidualMultiplier::of(262143ull*262145ull, 262145ull) == 262143);

// One instance per contiguous generate() invocation, shared by its tiles.
// Visit every residual 1 < q <= P in increasing n, including zero terms.
struct PackedResidual {
    const PackedTable* table;
    const u64 root;
    std::unique_ptr<uint32_t[]> next;
    uint32_t rank_mask = 0, rank_bits = 0;

    PackedResidual(const PackedTable* t, u64 size, u64 r) : table(t), root(r) {
        if (!table || size < max_bin_width || size <= root || table->bound <= root) return;
        next = std::make_unique<uint32_t[]>(root+1);
        rank_bits = std::bit_width(table->span);
        rank_mask = (1u << rank_bits) - 1;
    }

    bool active() const { return next != nullptr; }

    int32_t get(u64 n, u64 q) {
        if (q <= root || q > table->bound) throw std::runtime_error("prime outside packed index");
        const uint32_t k = ResidualMultiplier::of(n, q);
        if (!k || k > root) throw std::runtime_error("invalid residual multiplier");
        const u64 id = table->block(q);
        const PackedBlock& part = table->blocks[id];
        // High bits identify the block within this one k stream. A call
        // covers at most 2^24 terms. Even after rounding at both edges,
        // two blocks that far apart cannot share a tag (see residual.md).
        const uint32_t tag = uint32_t(id) << rank_bits;
        uint32_t j = next[k] ^ tag;
        // Zero means no rank yet. A different block sets a high bit.
        // In either case check the exact first prime against its mask.
        if (!j || j > rank_mask) j = part.index_of(q);
        if (j >= part.count) throw std::runtime_error("missing packed prime");
        next[k] = tag | (j+1);
        return part.code_at(j);
    }
};
