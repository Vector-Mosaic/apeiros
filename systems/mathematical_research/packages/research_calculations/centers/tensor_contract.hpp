// Full-center op4. Included in contract.cpp after the shared wire types.
// This is a factored mask representation, never an op3 index stream.
#pragma once

namespace tensor {
constexpr unsigned support = 4 * 6 * 10 * 82;
constexpr unsigned end_size = 12 * 84, odd_size = 8 * end_size;
static_assert(orbit == 8 * odd_size);

struct Mask {
    int8_t dyadic[8], seven[8], eleven[12], last[84];
};
static_assert(sizeof(Mask) == 112);

// Sort by the complete signed prefix, not a hash. Moving the first sign
// of each of the first three factors into the last one saves duplicate
// work even when the individually supplied masks are sign reversed.
struct Key {
    uint32_t seven, eleven, pattern;
    auto operator<=>(const Key&) const = default;
};

template<unsigned N>
struct Picks {
    uint8_t slot[N], positive;

    template<size_t M>
    bool decode(const int8_t (&mask)[M], int sign, uint32_t& code) {
        unsigned plus = 0, minus = N;
        for (unsigned i = 0; i < M; ++i) {
            const int digit = sign * mask[i];
            if (digit < -1 || digit > 1) return false;
            // Exact base-three encoding for q=7,11. No key for q=83.
            if constexpr (M < 84) code = code * 3 + (digit + 1);
            if (!digit) continue;
            if (plus == minus) return false;
            slot[digit > 0 ? plus++ : --minus] = i;
        }
        positive = plus;
        return plus == minus;
    }
};

struct Pattern {
    uint8_t dyadic;
    Picks<6> seven;
    Picks<10> eleven;
    Picks<82> last;

    bool decode(const Mask& m, Key& key, uint32_t id) {
        const unsigned parity = m.dyadic[0] ? 0 : 1;
        for (unsigned x = 0; x < 4; ++x) {
            const int v = m.dyadic[x];
            if (abs(v) != int((x & 1) == parity) || v != -m.dyadic[x+4]) return false;
        }
        auto first = [](const auto& v) {
            for (int x : v) if (x) return x;
            return 0;
        };
        const int a = m.dyadic[parity], b = first(m.seven), c = first(m.eleven);
        if (abs(b) != 1 || abs(c) != 1) return false;
        dyadic = 2 * parity + (a != m.dyadic[parity+2]);
        key = {dyadic, 0, id};
        // Keys < 4*3^8 and 3^12. The full scalar a*b*c is applied once.
        return seven.decode(m.seven, b, key.seven) &&
               eleven.decode(m.eleven, c, key.eleven) &&
               last.decode(m.last, a*b*c, key.eleven);
    }
};

// Advance around the HNF orbit in wire order, then assign each row to its
// four local projective coordinates. Zero inverse encodes the line infinity
// for odd q dividing m. There must be exactly one row in every product slot.
vector<unsigned> wire_map() {
    constexpr unsigned odd = 7 * 11 * 83;
    constexpr unsigned divisors[] = {1, 7, 11, 77, 83, 581, 913, 6391};
    auto inverse = [](unsigned m, unsigned q) {
        for (unsigned i = 1; i < q; ++i) if (m*i % q == 1) return i;
        return 0u;
    };
    array<array<unsigned, 3>, 8> inverses;
    for (unsigned i = 0; i < 8; ++i) {
        const unsigned m = divisors[i];
        inverses[i] = {inverse(m,7), inverse(m,11), inverse(m,83)};
    }
    vector<unsigned> wire(orbit, orbit);
    unsigned index = 0;
    for (unsigned turn = 0; turn < 8*odd; ++turn) {
        for (unsigned i = 0; i < 8; ++i) {
            unsigned m = divisors[i], width = 8*odd/m;
            if (turn >= width) continue;
            unsigned k = (13*turn + 5*m + 3) % width;
            auto line = [k](unsigned u, unsigned q) { return u ? (k*u)%q : q; };
            auto [a,b,c] = inverses[i];
            unsigned prefix = (line(a,7)*12 + line(b,11))*84 + line(c,83);
            unsigned slot = prefix*8 + k*m % 8; // every odd m is its own inverse mod 8
            require(index < orbit && slot < orbit && wire[slot] == orbit,
                    "invalid tensor HNF enumeration");
            wire[slot] = index++;
        }
    }
    require(index == orbit, "incomplete tensor HNF enumeration");
    return wire;
}

// Carry-free middle stages use four unsigned radix-2^48 digits of the
// original two's complement encoding, accumulated in *signed* i64 lanes.
// Every intermediate covers disjoint rows, at most 4*6*10*82 = 19,680.
// Even with an incoming carry, 19,680 * 2^48 < 2^63. Normalization modulo
// 2^192 recovers the signed result since 19,680 * 2^174 < 2^189.
constexpr unsigned lanes = 4;
struct alignas(64) Wide { i64 digit[columns * lanes]; };

void dyadic_sum(Wide& target, const Row& a, const Row& b, const Row& c, const Row& d) {
    // Two 48-bit limbs fit exactly in three adjacent wire words.
    auto lo = [](const uint32_t* x) { return i64(x[0]) | (i64(x[1] & 65535) << 32); };
    auto hi = [](const uint32_t* x) { return (i64(x[2]) << 16) | (x[1] >> 16); };
    #pragma omp simd
    for (unsigned j = 0; j < words/3; ++j) {
        const auto *x = &a[3*j], *y = &b[3*j], *z = &c[3*j], *w = &d[3*j];
        target.digit[2*j]   = lo(x) - lo(y) + lo(z) - lo(w);
        target.digit[2*j+1] = hi(x) - hi(y) + hi(z) - hi(w);
    }
}

void encode(uint32_t* dst, const i64* src) {
    i64 carry = 0;
    for (unsigned j = 0; j < lanes; j += 2) {
        const i64 a = src[j] + carry;
        const i64 b = src[j+1] + (a >> 48);
        carry = b >> 48;
        *dst++ = uint32_t(a);
        *dst++ = uint32_t((u64(a) >> 32) & 65535) | (uint32_t(b) << 16);
        *dst++ = uint32_t(u64(b) >> 16);
    }
}

// A tile spans eight real components, giving a 252 KiB q=7 reduction and
// a 21 KiB q=11 reduction for reuse by the q=83 masks on the same core.
constexpr unsigned tile = 8, tiles = (columns + tile - 1) / tile;
template<unsigned W> struct alignas(64) Tile { i64 digits[W]; };

template<unsigned W, unsigned N, class Source>
inline Tile<W> sum(const Picks<N>& axis, Source source) {
    Tile<W> out{};
    for (unsigned i = 0; i < axis.positive; ++i) {
        const i64* row = source(axis.slot[i]);
        #pragma omp simd
        for (unsigned k = 0; k < W; ++k) out.digits[k] += row[k];
    }
    for (unsigned i = axis.positive; i < N; ++i) {
        const i64* row = source(axis.slot[i]);
        #pragma omp simd
        for (unsigned k = 0; k < W; ++k) out.digits[k] -= row[k];
    }
    return out;
}

// Keep the hot path flat: both prefix reduction and GMP evaluation need
// random access to any pattern. Once all readers finish, hand each block
// to write(2) and release its anonymous pages immediately. No file mapping
// is involved, so a full disk still reports an ordinary write/sync error.
class Output {
    span<Row> remaining;
public:
    Output() = default;
    Output(const Output&) = delete;
    Output& operator=(const Output&) = delete;
    ~Output() {
        if (!remaining.empty()) munmap(remaining.data(), remaining.size_bytes());
    }
    span<Row> allocate(size_t count) {
        static_assert(is_trivially_default_constructible_v<Row> && is_trivially_destructible_v<Row>);
        require(count && remaining.empty(), "invalid tensor output allocation");
        void* p = mmap(nullptr, count*sizeof(Row), PROT_READ | PROT_WRITE,
                       MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
        require(p != MAP_FAILED, "could not allocate tensor output");
        remaining = {::new (p) Row[count], count};
        return remaining;
    }
    void write_and_release(const File& file) {
        const long page = sysconf(_SC_PAGESIZE);
        require(page > 0, "could not determine tensor output page size");
        // 2,048 rows align to every power-of-two page size up to 64 KiB.
        // On other page sizes, one page's row count also aligns exactly.
        const size_t batch = 2048*sizeof(Row) % page ? size_t(page) : 2048;
        while (!remaining.empty()) {
            const auto block = remaining.first(min(batch, remaining.size()));
            const auto tail = remaining.subspan(block.size());
            file.write_all(block.data(), block.size_bytes());
            require(munmap(block.data(), block.size_bytes()) == 0, "tensor output release failed");
            remaining = tail;
        }
    }
};

struct Request {
    unsigned patterns;
    unique_ptr<Pattern[]> masks;
    unique_ptr<Key[]> keys;
    unique_ptr<Row[]> data;

    explicit Request(const char* path, unsigned label_count) {
        File input(open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK));
        struct stat info{};
        require(fstat(input.fd, &info) == 0 && S_ISREG(info.st_mode), "expected regular tensor request");
        Header h{};
        input.read_all(&h, sizeof(h));
        require(!memcmp(h.magic, "RHMATH01", 8) && h.op == 4 && h.n == orbit &&
                h.width == columns && h.count && h.count <= label_count, "invalid tensor shape");
        patterns = h.count;
        const u64 origin = sizeof(h) + u64(patterns) * sizeof(Mask);
        require(u64(info.st_size) == origin + orbit * sizeof(Row), "invalid tensor byte count");
        masks.reset(new Pattern[patterns]);
        keys.reset(new Key[patterns]);
        int invalid = 0, failed = 0;
        #pragma omp parallel for reduction(|:invalid,failed) schedule(static)
        for (size_t start = 0; start < patterns; start += 128) {
            Mask batch[128];
            const auto n = min<size_t>(128, patterns - start);
            if (!input.read_at(batch, n*sizeof(Mask), sizeof(h) + start*sizeof(Mask))) {
                failed = 1;
                continue;
            }
            for (size_t j = 0; j < n; ++j) {
                const auto p = start + j;
                invalid |= !masks[p].decode(batch[j], keys[p], p);
            }
        }
        require(!failed && !invalid, "invalid or incomplete tensor masks");
        data.reset(new Row[orbit]);
        #pragma omp parallel reduction(|:invalid,failed)
        {
            const auto tid = omp_get_thread_num(), workers = omp_get_num_threads();
            const unsigned from = u64(orbit)*tid/workers, to = u64(orbit)*(tid+1)/workers;
            if (!input.read_at(data.get()+from, (to-from)*sizeof(Row), origin + from*sizeof(Row))) {
                failed = 1;
            } else {
                for (unsigned i = from; i < to; ++i) invalid |= outside_input_bound(data[i]);
            }
        }
        require(!failed && !invalid, "incomplete tensor rows or component outside the 174-bit bound");
        struct stat after{};
        require(fstat(input.fd, &after) == 0 && after.st_size == info.st_size &&
                after.st_mtim.tv_sec == info.st_mtim.tv_sec && after.st_mtim.tv_nsec == info.st_mtim.tv_nsec &&
                after.st_ctim.tv_sec == info.st_ctim.tv_sec && after.st_ctim.tv_nsec == info.st_ctim.tv_nsec,
                "tensor input changed during read");
    }

    unique_ptr<Wide[]> dyadic_table() {
        const auto wire = wire_map();
        array<bool,4> used{};
        for (size_t p = 0; p < patterns; ++p) used[masks[p].dyadic] = true;
        unique_ptr<Wide[]> first(new Wide[4*odd_size]);
        #pragma omp parallel for schedule(static)
        for (unsigned j = 0; j < odd_size; ++j) {
            auto row = [&](unsigned x) -> const Row& { return data[wire[j*8+x]]; };
            for (unsigned t = 0; t < 2; ++t) {
                const auto slot = 2*t;
                if (used[slot])
                    dyadic_sum(first[slot*odd_size+j], row(t), row(t+4), row(t+2), row(t+6));
                if (used[slot+1])
                    dyadic_sum(first[(slot+1)*odd_size+j], row(t), row(t+4), row(t+6), row(t+2));
            }
        }
        data.reset();
        return first;
    }

    struct Group { unsigned begin, end; };

    template<unsigned C>
    void reduce(const Wide* first, Row* output, Group group, unsigned col) const {
        constexpr unsigned W = C*lanes;
        const auto& head = masks[keys[group.begin].pattern];
        first += head.dyadic * odd_size;
        Tile<W> block[end_size], line[84];
        for (unsigned j = 0; j < end_size; ++j) {
            block[j] = sum<W>(head.seven, [=](unsigned b) {
                return first[b*end_size+j].digit + col*lanes;
            });
        }
        unsigned i = group.begin;
        while (i < group.end) {
            const auto& eleven = masks[keys[i].pattern].eleven;
            for (unsigned j = 0; j < 84; ++j) {
                line[j] = sum<W>(eleven, [&](unsigned c) { return block[c*84+j].digits; });
            }
            const auto code = keys[i].eleven;
            do {
                const auto p = keys[i].pattern;
                const auto out = sum<W>(masks[p].last, [&](unsigned d) { return line[d].digits; });
                for (unsigned j = 0; j < C; ++j)
                    encode(output[p].data()+(col+j)*limbs, out.digits+j*lanes);
                ++i;
            } while (i < group.end && keys[i].eleven == code);
        }
    }

    span<const Row> contract(Output& output) {
        const auto first = dyadic_table();
        sort(keys.get(), keys.get()+patterns);
        // Independent column tiles expose parallelism within a prefix. If
        // the workload concentrates on one prefix, split it into additional
        // pieces; each has at least enough suffix work to repay the repeated
        // prefix (6*1008 + 10*84 < 128*82 additions) except a short tail.
        const size_t workers = omp_get_max_threads();
        const size_t chunk = max<size_t>(128, (size_t(patterns)*tiles + 4*workers-1)/(4*workers));
        vector<Group> groups;
        for (size_t i = 0; i < patterns;) {
            size_t end = i+1;
            while (end < patterns && end-i < chunk && keys[end].seven == keys[i].seven) ++end;
            groups.push_back({unsigned(i), unsigned(end)});
            i = end;
        }
        auto result = output.allocate(patterns);
        #pragma omp parallel for schedule(dynamic)
        for (size_t t = 0; t < groups.size()*tiles; ++t) {
            auto group = groups[t/tiles];
            unsigned col = (t % tiles) * tile;
            if (col+tile <= columns) reduce<tile>(first.get(), result.data(), group, col);
            else reduce<columns % tile>(first.get(), result.data(), group, col);
        }
        int invalid = 0;
        #pragma omp parallel for reduction(|:invalid) schedule(static)
        for (size_t p = 0; p < patterns; ++p)
            invalid |= outside_input_bound(result[p], support << 14);
        require(!invalid, "tensor output outside the exact support bound");
        return result;
    }
};
} // namespace tensor
