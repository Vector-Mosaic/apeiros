// C90 finite center comparison. Exact signed fixed point in the GPU wire layout.
// Bounded staging fixtures only. This executable never accepts source or kernels.
#include <algorithm>
#include <array>
#include <bit>
#include <cerrno>
#include <charconv>
#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <gmp.h>
#include <iostream>
#include <memory>
#include <new>
#include <omp.h>
#include <optional>
#include <span>
#include <stdexcept>
#include <string>
#include <string_view>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <type_traits>
#include <unistd.h>
#include <vector>

namespace {
using namespace std;
using Clock = chrono::steady_clock;
double seconds(Clock::time_point start) {
    return chrono::duration<double>(Clock::now() - start).count();
}

constexpr unsigned orbit = 64512, degree = 105, columns = 2 * (degree + 1);
constexpr unsigned limbs = 6, words = columns * limbs;
using Row = array<uint32_t, words>;
static_assert(endian::native == endian::little && sizeof(Row) == 5088);
using u64 = uint64_t;
using i64 = int64_t;

void require(bool ok, const char* message) {
    if (!ok) throw runtime_error(message);
}

unsigned number(string_view s) {
    unsigned value = 0;
    auto [end, error] = from_chars(s.begin(), s.end(), value);
    require(error == errc{} && end == s.end() && value != 0, "expected a positive u32");
    return value;
}

// The public controls are exact power series with coefficients
// A*(i^phase/2)^j in x=4v. Each component of A is an integer times 2^-24.
// 144 - 24 - j stays positive, so the complete degree-105 table fits Q144.
u64 mix(u64 key) {
    key = (key ^ (key >> 30)) * 0xbf58476d1ce4e5b9ULL;
    key = (key ^ (key >> 27)) * 0x94d049bb133111ebULL;
    return key ^ (key >> 31);
}

void store_component(uint32_t* dst, i64 value, unsigned shift) {
    // Arithmetic shifts are defined in C++20. Sign-extend above the shifted word.
    for (unsigned i = 0; i < limbs; ++i) {
        const int offset = int(32 * i) - int(shift);
        dst[i] = offset <= -32 ? 0 : offset < 0 ? (u64(value) << -offset)
               : offset >= 64 ? -(value < 0) : value >> offset;
    }
}

void fixture(unsigned rows, unsigned seed) {
    require(rows <= orbit, "too many rows");
    unique_ptr<Row[]> values(new Row[rows]);
    #pragma omp parallel for schedule(static)
    for (unsigned r = 0; r < rows; ++r) {
        u64 key = mix((u64(seed) << 32) + r);
        auto amplitude = [](u64 a) { return i64(a & ((1ULL << 44) - 1)) - (1LL << 43); };
        i64 a = amplitude(key), b = amplitude(mix(key));
        for (unsigned j = 0; j <= degree; ++j) {
            store_component(values[r].data() + 2 * j * limbs, a, 120 - j);
            store_component(values[r].data() + (2 * j + 1) * limbs, b, 120 - j);
            switch (key >> 62) {
                case 1: swap(a, b); a = -a; break;
                case 2: a = -a; b = -b; break;
                case 3: swap(a, b); b = -b; break;
            }
        }
    }
    cout.write(reinterpret_cast<const char*>(values.get()), rows * sizeof(Row));
    require(bool(cout.flush()), "fixture write failed");
}

struct File {
    int fd;
    explicit File(int d): fd(d) { require(fd >= 0, "could not open fixture file"); }
    File(const File&) = delete;
    File& operator=(const File&) = delete;
    ~File() { if (fd >= 0) close(fd); }
    void read_all(void* p, size_t bytes) const {
        for (auto dst = static_cast<char*>(p); bytes;) {
            auto count = read(fd, dst, bytes);
            if (count < 0 && errno == EINTR) continue;
            require(count > 0, "short input");
            bytes -= count;
            dst += count;
        }
    }
    bool read_at(void* p, size_t bytes, off_t offset) const noexcept {
        for (auto dst = static_cast<char*>(p); bytes;) {
            const auto count = pread(fd, dst, bytes, offset);
            if (count < 0 && errno == EINTR) continue;
            if (count <= 0) return false;
            bytes -= count;
            dst += count;
            offset += count;
        }
        return true;
    }
    void write_all(const void* p, size_t bytes) const {
        for (auto src = static_cast<const char*>(p); bytes;) {
            auto count = write(fd, src, bytes);
            if (count < 0 && errno == EINTR) continue;
            require(count > 0, "short write");
            bytes -= count;
            src += count;
        }
    }
};

struct Header { char magic[8]; uint32_t op, count, n, width; };
static_assert(sizeof(Header) == 24);

bool outside_input_bound(const Row& row, int32_t limit = 16384) {
    bool invalid = false;
    for (unsigned i = 0; i < words; i += limbs) {
        const auto* value = row.data() + i;
        int32_t high = bit_cast<int32_t>(value[5]);
        invalid |= high >= limit || high < -limit ||
            (high == -limit && !(value[0] | value[1] | value[2] | value[3] | value[4]));
    }
    return invalid;
}

#include "tensor_contract.hpp"

struct Matrix {
    unsigned patterns, rows;
    vector<uint32_t> offsets;
    unique_ptr<int32_t[]> weights;
    unique_ptr<Row[]> data;
    explicit Matrix(const char* path, bool parallel) {
        File input(open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK));
        struct stat info{};
        require(fstat(input.fd, &info) == 0 && S_ISREG(info.st_mode), "expected regular request");
        Header h{};
        input.read_all(&h, sizeof(h));
        require(memcmp(h.magic, "RHMATH01", 8) == 0 && h.op == 3 &&
                h.n && h.n <= orbit && h.count && h.width == columns, "invalid center shape");
        patterns = h.count;
        rows = h.n;
        const u64 fixed = 24 + (u64(patterns) + 1) * 4 + rows * sizeof(Row);
        require(u64(info.st_size) >= fixed, "request shorter than its header implies");
        offsets.resize(size_t(patterns) + 1);
        input.read_all(offsets.data(), offsets.size() * 4);
        require(offsets[0] == 0 && fixed + 4ULL * offsets.back() == u64(info.st_size),
                "invalid offsets or byte count");
        for (unsigned p = 0; p < patterns; ++p) {
            auto begin = offsets[p], end = offsets[p + 1];
            require(begin <= end && end <= offsets.back() && end - begin <= rows, "invalid support");
        }
        weights.reset(new int32_t[offsets.back()]);
        data.reset(new Row[rows]);
        if (!parallel) {
            input.read_all(weights.get(), sizeof(int32_t) * offsets.back());
            input.read_all(data.get(), rows * sizeof(Row));
        }
        const auto weight_origin = off_t(sizeof(h) + offsets.size() * sizeof(uint32_t));
        const auto origin = info.st_size - off_t(rows * sizeof(Row));
        // Keep one immutable private copy for validation and use. Positional
        // reads into disjoint row spans leave the descriptor offset untouched.
        // No result or row reference ever points back into a mutable file.
        // Individual magnitudes < 2^174, at most 64,512 additions. Every exact
        // partial fits signed 192 bits irrespective of reduction order.
        int invalid = 0, failed = 0, bad_support = 0;
        #pragma omp parallel reduction(|:invalid,failed,bad_support)
        {
            const auto tid = omp_get_thread_num();
            const auto workers = omp_get_num_threads();
            const unsigned first = u64(patterns) * tid / workers;
            const unsigned last = u64(patterns) * (tid + 1) / workers;
            const unsigned low = offsets[first], high = offsets[last];
            if (parallel && !input.read_at(weights.get() + low, sizeof(int32_t) * (high - low),
                                            weight_origin + off_t(sizeof(int32_t) * low))) {
                failed = 1;
            } else {
                for (unsigned p = first; p < last; ++p) {
                    i64 prev = 0;
                    for (auto k = offsets[p]; k < offsets[p+1]; ++k) {
                        i64 index = abs(i64(weights[k]));
                        bad_support |= index <= prev || index > rows;
                        prev = index;
                    }
                }
            }
            const unsigned begin = u64(rows) * tid / workers;
            const unsigned end = u64(rows) * (tid + 1) / workers;
            if (parallel && !input.read_at(data.get() + begin, (end - begin) * sizeof(Row),
                                            origin + off_t(begin * sizeof(Row)))) {
                failed = 1;
            } else {
                for (unsigned r = begin; r < end; ++r) invalid |= outside_input_bound(data[r]);
            }
        }
        require(!failed, "short positional input");
        require(!bad_support, "expected increasing distinct one-based indices");
        struct stat after{};
        require(fstat(input.fd, &after) == 0 && after.st_size == info.st_size &&
                after.st_mtim.tv_sec == info.st_mtim.tv_sec && after.st_mtim.tv_nsec == info.st_mtim.tv_nsec &&
                after.st_ctim.tv_sec == info.st_ctim.tv_sec && after.st_ctim.tv_nsec == info.st_ctim.tv_nsec,
                "input changed during read");
        require(!invalid, "component outside the proven 174-bit magnitude bound");
    }
};

// Baseline uses a dense sign matrix and propagates carries at every addition.
void add(Row& total, const Row& input, bool negative) {
    const uint32_t mask = negative ? UINT32_MAX : 0;
    for (unsigned i = 0; i < words; i += limbs) {
        u64 carry = negative;
        for (unsigned l = i; l < i + limbs; ++l) {
            carry += total[l] + u64(input[l] ^ mask);
            total[l] = uint32_t(carry);
            carry >>= 32;
        }
    }
}

// Split each complete HNF orbit into its odd-prime coordinates and dyadic
// coordinate k/m mod 8, where odd m is its own inverse. This mapping must
// match geometry.orbit(). No coefficient values are inferred from geometry.
struct OrbitMap {
    static constexpr unsigned groups = orbit / 8;
    vector<unsigned> position, wire;
    OrbitMap(): position(orbit), wire(orbit, orbit) {
        constexpr unsigned odd = 7 * 11 * 83;
        unsigned index = 0;
        for (unsigned turn = 0; turn < 8 * odd; ++turn) {
            unsigned base = 0;
            for (unsigned m : {1, 7, 11, 77, 83, 581, 913, 6391}) {
                unsigned span = odd / m;
                if (turn < 8 * span) {
                    unsigned k = (13 * turn + 5 * m + 3) % (8 * span);
                    unsigned slot = (base + k % span) * 8 + (k * m) % 8;
                    require(index < orbit && slot < orbit && wire[slot] == orbit,
                            "non-bijective orbit map");
                    position[index] = slot;
                    wire[slot] = index++;
                }
                base += span;
            }
        }
        require(index == orbit, "incomplete orbit map");
    }
};

void fold_dyadic(Matrix& a) {
    require(a.rows == orbit, "dyadic folding requires a complete orbit");
    constexpr unsigned groups = OrbitMap::groups;
    const OrbitMap map;
    auto offsets = a.offsets;
    for (auto& offset : offsets) {
        require(offset % 4 == 0, "support cannot be split into quadruples");
        offset /= 4;
    }
    unique_ptr<int32_t[]> selectors(new int32_t[offsets.back()]);
    int invalid = 0;
    #pragma omp parallel for reduction(|:invalid) schedule(static)
    for (unsigned p = 0; p < a.patterns; ++p) {
        array<uint8_t, groups> pos{}, neg{};
        for (auto k = a.offsets[p]; k < a.offsets[p+1]; ++k) {
            int32_t w = a.weights[k];
            unsigned slot = map.position[abs(w)-1];
            (w > 0 ? pos : neg)[slot / 8] |= 1u << (slot % 8);
        }
        unsigned cursor = offsets[p];
        for (unsigned g = 0; g < groups; ++g) {
            unsigned mask = pos[g] | neg[g];
            if (!mask) continue;
            // Require exactly one parity and a sign reversal at t+4 in the
            // input itself. A malformed or unrelated support cannot pass.
            if ((mask != 0x55 && mask != 0xaa) ||
                neg[g] != uint8_t((pos[g] << 4) | (pos[g] >> 4)) ||
                cursor >= offsets[p+1]) {
                invalid = 1;
                break;
            }
            unsigned parity = mask == 0xaa;
            int first = (pos[g] >> parity) & 1;
            int second = (pos[g] >> (parity + 2)) & 1;
            unsigned choice = 2 * parity + (first != second);
            int32_t index = 1 + choice * groups + g;
            selectors[cursor++] = first ? index : -index;
        }
        invalid |= cursor != offsets[p+1];
    }
    require(!invalid, "invalid dyadic character signs");
    // The four reusable rows per group are D_t +/- D_(t+2), t in {0,1},
    // D_t = A_t - A_(t+4). Each row has magnitude below 2^176. All partial
    // sums use disjoint original terms, so the original 2^190 bound holds.
    unique_ptr<Row[]> folded(new Row[4 * groups]);
    #pragma omp parallel for schedule(static)
    for (unsigned g = 0; g < groups; ++g) {
        auto row = [&](unsigned t) -> const Row& { return a.data[map.wire[8*g + t]]; };
        for (unsigned t = 0; t < 2; ++t) {
            Row x = row(t), y = row(t+2);
            add(x, row(t+4), true);
            add(y, row(t+6), true);
            for (unsigned s = 0; s < 2; ++s) {
                auto& target = folded[(2*t+s)*groups + g];
                target = x;
                add(target, y, s);
            }
        }
    }
    a.rows = 4 * groups;
    a.data = move(folded);
    a.offsets = move(offsets);
    a.weights = move(selectors);
}

// A folded row is an internal sum and can require two extra bits. A new
// standalone request is subject to the original, stricter input contract.
// Reject the export before creating any file if that contract cannot hold.
int export_folded(const char* input, const char* output) {
    auto start = Clock::now();
    Matrix a(input, true);
    double read_time = seconds(start);
    auto phase = Clock::now();
    fold_dyadic(a);
    double fold_time = seconds(phase);
    phase = Clock::now();
    int invalid = 0;
    #pragma omp parallel for reduction(|:invalid) schedule(static)
    for (unsigned r = 0; r < a.rows; ++r) invalid |= outside_input_bound(a.data[r]);
    if (invalid) {
        cout << "{\"eligible\":false,\"reason\":\"component_bound\"}\n";
        return 3;
    }
    // An arbitrary valid quadruple input may use a different choice per
    // group. Retain the increasing absolute index contract for every tile.
    #pragma omp parallel for schedule(static)
    for (unsigned p = 0; p < a.patterns; ++p) {
        auto first = a.weights.get() + a.offsets[p];
        auto last = a.weights.get() + a.offsets[p+1];
        auto order = [](int32_t x, int32_t y) { return abs(x) < abs(y); };
        if (!is_sorted(first, last, order)) sort(first, last, order);
    }
    double validate_time = seconds(phase);
    phase = Clock::now();
    File file(open(output, O_CREAT | O_EXCL | O_NOFOLLOW | O_WRONLY, 0600));
    Header h{{}, 3, a.patterns, a.rows, columns};
    memcpy(h.magic, "RHMATH01", 8);
    file.write_all(&h, sizeof(h));
    file.write_all(a.offsets.data(), a.offsets.size() * sizeof(uint32_t));
    file.write_all(a.weights.get(), a.offsets.back() * sizeof(int32_t));
    file.write_all(a.data.get(), a.rows * sizeof(Row));
    require(fsync(file.fd) == 0, "folded request sync failed");
    struct stat stored{};
    require(fstat(file.fd, &stored) == 0, "cannot measure folded request");
    cout.precision(10);
    cout << "{\"eligible\":true,\"patterns\":" << a.patterns << ",\"rows\":" << a.rows
         << ",\"terms\":" << a.offsets.back() << ",\"columns\":" << columns
         << ",\"input_bytes\":" << stored.st_size << ",\"allocated_bytes\":" << stored.st_blocks * 512
         << ",\"read_validate_seconds\":" << read_time << ",\"fold_seconds\":" << fold_time
         << ",\"export_validate_seconds\":" << validate_time << ",\"write_sync_seconds\":" << seconds(phase)
         << ",\"native_seconds\":" << seconds(start) << "}\n";
    return 0;
}

// A 32-bit digit times fewer than 2^16 signed unit weights fits i64. The
// compiler can process many adjacent digits without a carry dependency.
// Apply one carry chain per output at the end of a chunk.
void accumulate_digits(Row& out, const Matrix& a, unsigned start, unsigned end) {
    alignas(64) i64 sums[words] = {};
    for (unsigned k = start; k < end; ++k) {
        int32_t w = a.weights[k];
        auto* row = a.data[abs(w) - 1].data();
        if (w > 0) {
            #pragma omp simd
            for (unsigned i = 0; i < words; ++i) sums[i] += row[i];
        } else {
            #pragma omp simd
            for (unsigned i = 0; i < words; ++i) sums[i] -= row[i];
        }
    }
    for (unsigned i = 0; i < words; i += limbs) {
        i64 carry = 0;
        for (unsigned l = i; l < i + limbs; ++l) {
            carry += sums[l];
            out[l] = uint32_t(carry);
            carry >>= 32;
        }
    }
}

vector<Row> contract(const Matrix& a, bool sparse) {
    vector<int8_t> signs;
    if (!sparse) {
        signs.resize(size_t(a.patterns) * a.rows);
        #pragma omp parallel for schedule(static)
        for (unsigned p = 0; p < a.patterns; ++p) {
            for (auto k = a.offsets[p]; k < a.offsets[p + 1]; ++k) {
                int32_t w = a.weights[k];
                signs[size_t(p) * a.rows + abs(w) - 1] = w > 0 ? 1 : -1;
            }
        }
    }
    // Split a long pattern between workers when there are few active patterns.
    const unsigned chunks = max(1u, min((a.rows + 127) / 128,
                                        2u * omp_get_max_threads() / a.patterns));
    vector<Row> parts(size_t(a.patterns) * chunks);
    #pragma omp parallel for schedule(static)
    for (size_t task = 0; task < parts.size(); ++task) {
        const unsigned p = task / chunks, c = task % chunks;
        auto part = [c, chunks](unsigned length, unsigned plus) {
            return unsigned(u64(length) * (c + plus) / chunks);
        };
        if (sparse) {
            auto start = a.offsets[p], length = a.offsets[p + 1] - start;
            accumulate_digits(parts[task], a, start + part(length, 0), start + part(length, 1));
        } else {
            auto* weight = signs.data() + size_t(p) * a.rows;
            for (auto r = part(a.rows, 0); r < part(a.rows, 1); ++r) {
                if (weight[r]) add(parts[task], a.data[r], weight[r] < 0);
            }
        }
    }
    vector<Row> result(a.patterns);
    #pragma omp parallel for schedule(static)
    for (unsigned p = 0; p < a.patterns; ++p) {
        for (unsigned c = 0; c < chunks; ++c)
            add(result[p], parts[size_t(p) * chunks + c], false);
    }
    return result;
}

struct Record {
    u64 id, center;
    uint32_t pattern;
    int32_t x, y, sign;
    bool operator==(const Record&) const = default;
};
static_assert(sizeof(Record) == 32);

struct Term { uint32_t pattern; int32_t x, y, sign; };
static_assert(sizeof(Term) == 16);

struct Labels {
    unsigned center, patterns;
    bool distinct;
    vector<Term> terms;
    Labels(unsigned tag, unsigned p, unsigned count, string_view kind, const char* path)
            : center(tag), patterns(p), distinct(kind == "distinct") {
        require(!distinct || (count == patterns && has_single_bit(count)),
                "distinct labels require a power-of-two pattern bijection");
        if (!path) return;
        File input(open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK));
        struct stat info{};
        require(fstat(input.fd, &info) == 0 && S_ISREG(info.st_mode)
                && u64(info.st_size) == count * sizeof(Term), "invalid plan schedule length");
        terms.resize(count);
        input.read_all(terms.data(), count * sizeof(Term));
        vector<uint8_t> seen(patterns);
        for (const auto& t : terms) {
            require(t.pattern < patterns && t.x >= -90 && t.x <= 90 && t.y >= -90 && t.y <= 90
                    && (t.sign == 1 || t.sign == -1), "invalid plan term");
            seen[t.pattern] = 1;
        }
        require(find(seen.begin(), seen.end(), 0) == seen.end(), "incomplete plan coverage");
        distinct = count == patterns;
    }
    Record operator()(unsigned id) const {
        if (!terms.empty()) {
            const Term& t = terms[id];
            return {id, center, t.pattern, t.x, t.y, t.sign};
        }
        u64 v = mix((u64(center) << 32) + id);
        unsigned p = distinct ? (0x9e3779b1u * id + center) & (patterns - 1)
                              : unsigned(v % patterns);
        // |x+i y|/128 < 1. Each dimension is an exact signed dyadic.
        return {id, center, p, int((v >> 24) % 181) - 90,
                int((v >> 40) % 181) - 90, v >> 63 ? -1 : 1};
    }
};

// These integers deliberately exceed the width of the contraction kernel.
// They certify the exact evaluation of P((x+iy)/128) with common denominator
// 2^(144 + 7*105), including points near the edge of the approximation disk.
struct Integer {
    mpz_t z;
    Integer() { mpz_init(z); }
    Integer(const Integer&) = delete;
    Integer& operator=(const Integer&) = delete;
    ~Integer() { mpz_clear(z); }
    void decode(const uint32_t* digits, unsigned shift, const Integer& wrap) {
        mpz_import(z, limbs, -1, sizeof(uint32_t), 0, 0, digits);
        if (digits[5] >> 31) mpz_sub(z, z, wrap.z);
        mpz_mul_2exp(z, z, shift);
    }
    string decimal() const {
        string result(mpz_sizeinbase(z, 10) + 2, '\0');
        mpz_get_str(result.data(), 10, z);
        result.resize(strlen(result.c_str()));
        return result;
    }
};
struct Complex {
    Integer real, imag;
    void plus(const Complex& other) {
        mpz_add(real.z, real.z, other.real.z);
        mpz_add(imag.z, imag.z, other.imag.z);
    }
    void minus(const Complex& other) {
        mpz_sub(real.z, real.z, other.real.z);
        mpz_sub(imag.z, imag.z, other.imag.z);
    }
};

struct Evaluation {
    span<const Row> rows;
    Integer wrap;
    unique_ptr<Complex[]> coefficients;
    void decode(Complex& value, unsigned p, unsigned j) const {
        const auto* digits = rows[p].data() + j * 2 * limbs;
        value.real.decode(digits, 7 * (degree - j), wrap);
        value.imag.decode(digits + limbs, 7 * (degree - j), wrap);
    }
    explicit Evaluation(span<const Row> input, bool decode_on_use) : rows(input) {
        mpz_setbit(wrap.z, 192);
        // Cache multiprecision coefficients only when they will be reused.
        // A one-to-one label stream and high-density tensor schedules decode
        // into thread-local scratch, avoiding a GMP cache per pattern.
        if (decode_on_use) return;
        coefficients.reset(new Complex[rows.size() * (degree + 1)]);
        for (size_t p = 0; p < rows.size(); ++p) {
            for (unsigned j = 0; j <= degree; ++j)
                decode(coefficients[p * (degree + 1) + j], p, j);
        }
    }
    void evaluate(Complex& result, unsigned count, const Labels& labels, const vector<Record>& table) const {
        const bool distinct = !coefficients;
        #pragma omp parallel
        {
            Complex total, sum, current;
            Integer tmp;
            #pragma omp for schedule(static)
            for (unsigned i = 0; i < count; ++i) {
                Record r = table.empty() ? labels(i) : table[i];
                auto* poly = distinct ? nullptr : coefficients.get() + size_t(r.pattern) * (degree + 1);
                if (distinct) decode(sum, r.pattern, degree);
                else {
                    mpz_set(sum.real.z, poly[degree].real.z);
                    mpz_set(sum.imag.z, poly[degree].imag.z);
                }
                for (int j = degree - 1; j >= 0; --j) {
                    mpz_mul_si(tmp.z, sum.real.z, r.x);
                    if (r.y < 0) mpz_addmul_ui(tmp.z, sum.imag.z, -r.y);
                    else mpz_submul_ui(tmp.z, sum.imag.z, r.y);
                    mpz_mul_si(sum.imag.z, sum.imag.z, r.x);
                    if (r.y < 0) mpz_submul_ui(sum.imag.z, sum.real.z, -r.y);
                    else mpz_addmul_ui(sum.imag.z, sum.real.z, r.y);
                    if (distinct) decode(current, r.pattern, j);
                    const auto& term = distinct ? current : poly[j];
                    mpz_add(sum.real.z, tmp.z, term.real.z);
                    mpz_add(sum.imag.z, sum.imag.z, term.imag.z);
                }
                if (r.sign > 0) total.plus(sum);
                else total.minus(sum);
            }
            #pragma omp critical
            { result.plus(total); }
        }
    }
};

void run(string_view kernel, bool sort_file, const char* path, const char* answer,
         const char* scratch, unsigned seed, unsigned count, bool parallel, string_view kind,
         const char* schedule) {
    auto start = Clock::now();
    const bool compact = kernel == "tensor";
    optional<Matrix> matrix;
    optional<tensor::Request> factored;
    if (compact) factored.emplace(path, count);
    else matrix.emplace(path, parallel);
    const unsigned patterns = compact ? factored->patterns : matrix->patterns;
    const Labels labels(seed, patterns, count, kind, schedule);
    const unsigned rows = compact ? orbit : matrix->rows;
    const u64 terms = compact ? tensor::support * u64(patterns) : matrix->offsets.back();
    double read_time = seconds(start);
    auto phase = Clock::now();
    const bool fold = kernel == "folded";
    if (fold) fold_dyadic(*matrix);
    const double fold_time = fold ? seconds(phase) : 0.;
    const u64 effective_terms = fold ? matrix->offsets.back() : terms;
    vector<Row> ordinary;
    tensor::Output tensor_rows;
    span<const Row> sums;
    if (compact) {
        sums = factored->contract(tensor_rows);
        factored.reset();
    } else {
        ordinary = contract(*matrix, kernel != "dense");
        sums = ordinary;
    }
    double contract_time = seconds(phase);
    phase = Clock::now();
    vector<Record> records;
    uint64_t allocated = 0;
    if (sort_file) {
        records.resize(count);
        #pragma omp parallel for schedule(static)
        for (unsigned i = 0; i < count; ++i) records[i] = labels(i);
        string tmp = string(scratch) + "/.labels.XXXXXX";
        File file(mkstemp(tmp.data()));
        require(unlink(tmp.c_str()) == 0, "failed to unlink private scratch");
        file.write_all(records.data(), count * sizeof(Record));
        require(fsync(file.fd) == 0, "scratch sync failed");
        struct stat s{};
        require(fstat(file.fd, &s) == 0, "cannot measure temporary allocation");
        allocated = uint64_t(s.st_blocks) * 512;
        require(lseek(file.fd, 0, SEEK_SET) == 0, "cannot rewind sorted route");
        file.read_all(records.data(), count * sizeof(Record));
        for (unsigned i = 0; i < count; ++i)
            require(records[i] == labels(i), "scratch stream differs from inputs");
        sort(records.begin(), records.end(), [](const Record& a, const Record& b) {
            return a.pattern < b.pattern || (a.pattern == b.pattern && a.id < b.id);
        });
    }
    double route_time = seconds(phase);
    phase = Clock::now();
    Complex total;
    Evaluation(sums, labels.distinct || compact).evaluate(total, count, labels, records);
    double evaluate_time = seconds(phase);
    File result(open(answer, O_CREAT | O_EXCL | O_NOFOLLOW | O_WRONLY, 0600));
    const auto result_rows = sums.size(), result_bytes = sums.size_bytes();
    if (compact) {
        sums = {};
        tensor_rows.write_and_release(result);
    } else {
        result.write_all(sums.data(), result_bytes);
    }
    require(fsync(result.fd) == 0, "result sync failed");
    struct stat stored{};
    require(fstat(result.fd, &stored) == 0 && S_ISREG(stored.st_mode) &&
            u64(stored.st_size) == result_bytes, "unexpected answer size");
    struct rusage usage{};
    require(getrusage(RUSAGE_SELF, &usage) == 0, "getrusage failed");
    cout.precision(10);
    cout << "{\"patterns\":" << result_rows << ",\"rows\":" << rows
         << ",\"reader\":\"" << (parallel ? "parallel" : "serial") << "\""
         << ",\"terms\":" << terms << ",\"columns\":" << columns
         << ",\"effective_terms\":" << effective_terms << ",\"fold_seconds\":" << fold_time
         << ",\"labels\":\"" << kind << "\",\"schedule_bytes\":" << labels.terms.size() * sizeof(Term)
         << ",\"outer_records\":" << count << ",\"scratch_bytes\":" << allocated
         << ",\"process_maxrss_kib\":" << usage.ru_maxrss << ",\"omp_threads\":" << omp_get_max_threads()
         << ",\"read_validate_seconds\":" << read_time << ",\"contract_seconds\":" << contract_time
         << ",\"routing_seconds\":" << route_time << ",\"evaluate_seconds\":" << evaluate_time
         << ",\"native_seconds\":" << seconds(start)
         << ",\"denominator_bits\":" << 144 + 7 * degree
         << ",\"real\":\"" << total.real.decimal() << "\",\"imag\":\"" << total.imag.decimal() << "\"}\n";
}
} // namespace

int main(int argc, char** argv) {
    try {
        if (argc == 2 && string_view(argv[1]) == "--help") {
            cout << "contract fixture ROWS SEED > values.le\n"
                 << "contract fold REQUEST OUTPUT (exit 3 if folded values exceed wire bounds)\n"
                 << "contract run dense|sparse|folded sorted|fused REQUEST RESULT SCRATCH SEED COUNT "
                    "[parallel|serial [repeated|distinct|plan SCHEDULE]]\n"
                 << "contract run tensor fused REQUEST RESULT SCRATCH SEED COUNT parallel plan SCHEDULE\n"
                 << "Tensor requires full op4 signed masks. Other center routes require op3.\n"
                 << "A plan schedule contains COUNT little-endian (u32 pattern, i32 x, i32 y, i32 sign).\n"
                 << "Only for finite, staged centers. All integer arguments are positive.\n";
            return 0;
        }
        if (argc == 4 && string_view(argv[1]) == "fixture") {
            fixture(number(argv[2]), number(argv[3]));
            return 0;
        }
        if (argc == 4 && string_view(argv[1]) == "fold") return export_folded(argv[2], argv[3]);
        if (argc >= 9 && argc <= 12 && string_view(argv[1]) == "run") {
            string_view kernel = argv[2], route = argv[3];
            string_view reader = argc >= 10 ? argv[9] : "parallel";
            string_view labels = argc >= 11 ? argv[10] : "repeated";
            require(reader == "parallel" || reader == "serial", "invalid reader");
            require(argc == 12 ? labels == "plan" : (labels == "distinct" || labels == "repeated"),
                    "invalid labels or missing plan schedule");
            if (kernel == "tensor") {
                require(route == "fused" && reader == "parallel" && labels == "plan",
                        "tensor requires fused, parallel and a supplied plan");
            } else {
                require(kernel == "dense" || kernel == "sparse" || kernel == "folded", "invalid kernel");
            }
            require(route == "sorted" || route == "fused", "invalid route");
            run(kernel, route == "sorted", argv[4], argv[5], argv[6],
                number(argv[7]), number(argv[8]), reader == "parallel", labels,
                argc == 12 ? argv[11] : nullptr);
            return 0;
        }
        cerr << "Use contract --help for the staging protocol.\n";
        return 2;
    } catch (const exception& e) {
        cerr << "center contraction failed: " << e.what() << "\n";
        return 1;
    }
}
