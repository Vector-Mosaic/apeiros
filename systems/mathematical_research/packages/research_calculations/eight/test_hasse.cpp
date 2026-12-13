// Standalone staging check. Build with the same ISA flags as ifma.cpp for
// both paths, or with no ISA extensions for the portable path alone.
#include "hasse.hpp"

#include <iostream>
#include <memory>

namespace {
using namespace eight;

void require(bool ok, const char *why) {
    if (!ok) throw std::runtime_error(why);
}

// Independent, bounded trial division for a handful of small windows.
u64 next_prime(u64 lower, bool three_mod_four = false) {
    for (u64 p = lower | 1; p < limit; p += 2) {
        if (three_mod_four && p % 4 != 3) continue;
        u64 k = 3;
        for (; k*k <= p && p%k != 0; k += 2) {}
        if (k*k > p) return p;
    }
    throw std::runtime_error("empty prime window");
}

template<class F> struct Checks {
    using Search = Hasse<F>;
    using Scratch = typename Search::Scratch;
    using Row = typename Search::Row;
    using Probes = std::array<Probe, F::lanes>;
    using Evidence = std::array<Witnesses, F::lanes>;
    int paired = 0, fallback = 0;
    u64 checked = 0;

    // Compare each canonical result with ordinary wide integer arithmetic,
    // independent of both Montgomery implementations. Include exact limb
    // multiples for both R=2^52 and R=2^64, and mixed lane carries.
    void arithmetic() {
        const u64 starts[] = {1024, 65536, 1327104, 1<<27, 1<<30,
                              u64{1}<<33, 41226470000, limit-1024};
        auto value = [](u64 p, int i) -> u64 {
            const u64 values[] = {0, 1, 2, p-1, p-2, p/2, p/2+1, (u64{1}<<26)%p,
                                  (u64{1}<<32)%p, (u64{1}<<35)%p};
            return values[i%10];
        };
        for (int base = 0; base < 8; base += F::lanes) {
            Row mod, factor, x, y;
            for (int k = 0; k < F::lanes; ++k) {
                mod[k] = next_prime(starts[base+k]);
                factor[k] = F::montgomery_factor(mod[k]);
            }
            Search s;
            s.p = Search::vector(mod);
            s.inv = Search::vector(factor);
            for (int i = 0; i < 10; ++i) for (int j = 0; j < 10; ++j) {
                for (int k = 0; k < F::lanes; ++k) {
                    x[k] = value(mod[k], i+k);
                    y[k] = value(mod[k], j+2*k);
                }
                const auto a = Search::vector(x), b = Search::vector(y);
                const auto add = Search::unpack(s.add(a,b));
                const auto sub = Search::unpack(s.sub(a,b));
                const auto mul = Search::unpack(s.mul(a,b));
                for (int k = 0; k < F::lanes; ++k) {
                    const u64 p = mod[k];
                    require(add[k] == (x[k]+y[k])%p, "addition mismatch");
                    require(sub[k] == (x[k]+p-y[k])%p, "subtraction mismatch");
                    require(mul[k] < p && (u128(mul[k]) << F::shift)%p == u128(x[k])*y[k]%p,
                            "noncanonical or incorrect Montgomery product");
                }
            }
            // The center ladder delays reduction of additions. Include
            // the full loose range at the top of the allowed prime range.
            for (int j=0; j<9; ++j) {
                for (int k=0; k<F::lanes; ++k) {
                    x[k] = 9*mod[k]-1;
                    y[k] = (j+1)*mod[k]-(k%2 ? 2 : 1);
                }
                const auto got = Search::unpack(s.mul(Search::vector(x),Search::vector(y)));
                for (int k=0; k<F::lanes; ++k)
                    require(got[k]<mod[k] && (u128(got[k])<<F::shift)%mod[k] ==
                            u128(x[k])*y[k]%mod[k], "loose product mismatch");
            }
        }
    }

    // Mixed multiplier widths include infinity, its neighbors, and a
    // point with x(Q)=0. Compare both projective coordinates with the
    // complete Jacobian formulas, without using the table inverses.
    void centers(const Search& s, const Probes& probes) {
        using V = typename Search::V;
        u64 largest = 0;
        for (const auto& probe : probes) largest = std::max(largest,probe.p);
        const int bits = 64 - __builtin_clzll(largest);
        const u64 mask = (u64{1}<<(bits+1))-1;
        Row random;
        for (int k=0; k<F::lanes; ++k)
            random[k] = (probes[k].p*0x9e3779b97f4a7c15ULL)&mask;
        const V values[] = {V{},V{}+1,V{}+2,s.p,s.p+1,s.p+2,Search::vector(random),V{}+mask};
        for (const V n : values) {
            const auto a = s.times(n,bits+1), b = s.center_point(n,bits+1);
            const V finite = ~Search::zero_mask(a.z);
            require(!F::any(Search::zero_mask(a.z)^Search::zero_mask(b.z)),
                    "ladder infinity mismatch");
            const V aa = s.sq(a.z), bb = s.sq(b.z);
            require(!F::any(finite & (s.mul(a.x,bb)^s.mul(b.x,aa))),
                    "ladder abscissa mismatch");
            require(!F::any(finite & (s.mul(a.y,s.mul(b.z,bb))^s.mul(b.y,s.mul(a.z,aa)))),
                    "ladder sign mismatch");
        }

        constexpr int columns = Search::w;
        V factors[columns], inverse[columns];
        factors[0] = s.q.y;
        for (int i=1; i<columns; ++i) factors[i] = s.twice(factors[i-1]);
        std::copy_n(factors,columns,inverse);
        require(s.template invert_columns<columns>(inverse,bits), "valid column failed");
        for (int i=0; i<columns; ++i)
            require(!F::any(s.mul(factors[i],inverse[i])^s.one), "wrong column inverse");
        for (int i=0; i<columns; ++i) {
            std::copy_n(factors,columns,inverse);
            Row invalid = Search::unpack(factors[i]);
            invalid[i%F::lanes] = 0;
            inverse[i] = Search::vector(invalid);
            require(!s.template invert_columns<columns>(inverse,bits), "zero column accepted");
        }
    }

    // Deliberately adversarial matcher input. Every X shares its bucket
    // and tag. Exercise an absent key, a deep chain hit, both Y signs,
    // infinity, and a duplicate baby. Each lane uses different coordinates.
    void collisions() {
        constexpr u64 p = 1000000007;
        typename Search::Point points[8];
        for (int j = 0; j < 8; ++j) {
            Row x, y, z;
            for (int k = 0; k < F::lanes; ++k) {
                const int label = j == 5 ? 0 : j == 6 ? 2 : j;
                x[k] = 31 + (label+8*k)*65536;
                y[k] = 1 + label + 8*k;
                if (j == 6) y[k] = p-y[k];
                z[k] = j != 7;
            }
            points[j] = {Search::vector(x), Search::vector(y), Search::vector(z)};
        }
        for (int k = 0; k < F::lanes; ++k) {
            const int sign = k%2 ? -1 : 1;
            Witnesses a;
            Search::match_lane(points, k, 4, 4, 4, p, p+1, 128, sign, a);
            require(a.usable && a.count == 3 && a.candidates[0] == -8*sign &&
                    a.candidates[1] == -21*sign && a.candidates[2] == -27*sign,
                    "incorrect collision or sign handling");
        }
        points[3].x = points[0].x;
        Witnesses b;
        Search::match_lane(points, 0, 4, 4, 4, p, p+1, 128, 1, b);
        require(!b.usable, "failed to reject a duplicate baby");
    }

    static bool same(const Witnesses& a, const Witnesses& b) {
        return a.usable == b.usable && a.count == b.count &&
            std::equal(a.candidates.begin(), a.candidates.begin()+a.count, b.candidates.begin());
    }

    // E: y²=x³+x over F_199 has 200 points by sign cancellation.
    // Select a generator by the prime divisors of 200, then check
    // every finite prefix and the first interior infinity.
    void endpoint() {
        using V = typename Search::V;
        constexpr u64 p = 199;
        Search s;
        s.p = V{}+p;
        s.inv = V{}+F::montgomery_factor(p);
        auto encode = [](u64 n) { return V{}+u64((u128(n)<<F::shift)%p); };
        s.one = s.a = encode(1);
        bool found = false;
        for (u64 x=1; x<p && !found; ++x) {
            for (u64 y=1; y<p; ++y) {
                if ((x*x*x+x)%p != y*y%p) continue;
                s.q = {encode(x),encode(y),s.one};
                found = F::any(s.times(V{}+100,8).z) && F::any(s.times(V{}+40,8).z);
                break;
            }
        }
        require(found && !F::any(s.times(V{}+200,8).z), "missing point of order 200");
        auto work = std::make_unique<Scratch>();
        // [201]Q=Q. The first giant gives the unique witness zero
        // whenever the prefix is informative.
        s.jacobian_table(*work,199,200,V{}+201,8);
        for (int j=0; j<200; ++j)
            require(!F::any(Search::zero_mask(work->points[j].z)), "infinite test point");
        for (int m=1; m<200; ++m) {
            for (int k=0; k<F::lanes; ++k) {
                Witnesses full, fast;
                Search::match_lane(work->points,k,m,199,1,p,201,28,1,full);
                Search::template match_lane<true>(work->points,k,m,199,1,p,201,28,1,fast);
                require(same(full,fast) && fast.usable==(m<100), "endpoint mismatch");
                if (fast.usable)
                    require(fast.count==1 && !fast.candidates[0], "wrong endpoint trace");
            }
        }
        int start = 0;
        // These deliberately oversized tables require extra multiplier bits.
        require(!s.paired_table(*work,201,1,V{}+201,13,start), "missed an interior infinity");
        s.jacobian_table(*work,201,202,V{}+201,13);
        require(!F::any(work->points[199].z), "missing interior infinity");
        Witnesses rejected;
        Search::match_lane(work->points,0,201,201,1,p,201,28,1,rejected);
        require(!rejected.usable, "accepted an exceptional probe");
    }

    // In addition to comparing witnesses, verify every live affine point.
    // Most table entries never produce a match for the supplied probe.
    void compare_points(const Search& search, const Probes& probes) {
        u64 max_p = 0;
        for (const auto& probe : probes) max_p = std::max(max_p, probe.p);
        const int bits = 64 - __builtin_clzll(max_p);
        const int h = isqrt(4*max_p), m = isqrt(h)+1;
        const int giants = 2*h/(2*m+1)+1;
        typename Search::Row center;
        for (int k = 0; k < F::lanes; ++k)
            center[k] = probes[k].p + 1 - isqrt(4*probes[k].p) + m;
        const auto c = Search::vector(center);
        auto previous = std::make_unique<Scratch>();
        auto current = std::make_unique<Scratch>();
        int start = 0;
        search.jacobian_table(*previous, m, m+giants, c, bits);
        require(search.paired_table(*current, m, giants, c, bits, start), "paired replay failed");
        for (int j = 0; j < m+giants; ++j) {
            const auto& a = previous->points[j];
            const auto& b = current->points[j < m ? j : j-m+start];
            require(!F::any(Search::zero_mask(a.z)) && !F::any(b.z ^ search.one),
                    "unexpected infinite or non-affine point");
            require(!F::any(a.x ^ b.x) && !F::any(a.y ^ b.y), "point mismatch");
            checked += F::lanes;
        }
    }

    bool compare(const Probes& probes, Evidence& actual) {
        Search search;
        Evidence reference;
        require(!search.resolve_impl(probes.data(), reference.data(), false), "baseline changed");
        const bool used = search.resolve_impl(probes.data(), actual.data(), true);
        centers(search,probes);
        for (int k = 0; k < F::lanes; ++k)
            require(same(reference[k], actual[k]), "ordered witnesses differ");
        if constexpr (F::lanes > 1) {
            auto reversed = probes;
            std::reverse(reversed.begin(), reversed.end());
            Evidence reordered;
            Search{}.resolve(reversed.data(), reordered.data());
            for (int k = 0; k < F::lanes; ++k)
                require(same(actual[k], reordered[F::lanes-1-k]), "lane permutation changed result");
        }
        if (used) {
            ++paired;
            compare_points(search, probes);
        } else {
            ++fallback;
        }
        return used;
    }

    // y^2=x^3+x and every nonzero twist have trace zero when p=3 mod 4:
    // the character contributions for x and -x cancel. Set H=m+j(2m+1)
    // so giant j is exactly [p+1]Q, necessarily the point at infinity.
    // With width 33, j=49 hits a seed, and j=50 a denominator.
    void infinity(int m, int j) {
        const u64 h = m+j*(2*m+1);
        u64 p = next_prime((h*h+3)/4, true);
        require(isqrt(4*p) == h && isqrt(h)+1 == u64(m), "incorrect infinity fixture");
        for (int attempt = 0; attempt <= 24; ++attempt) {
            Probes probes;
            probes.fill(Probe({p,1,0}, attempt));
            Evidence result;
            require(!compare(probes, result), "failed to fall back at infinity");
            if (result[0].usable && result[0].count == 1) {
                require(result[0].candidates[0] == 0, "incorrect trace at infinity");
                return;
            }
        }
        throw std::runtime_error("inconclusive infinity fixture");
    }

    void run() {
        arithmetic();
        collisions();
        endpoint();
        // Threshold-adjacent inputs, full and partial rows of several
        // sizes, realistic high windows and the exclusive upper bound.
        Probes probes;
        for (u64 first : std::array<u64, 11>{
                1024, 98304, 1326080, 1327104, 1<<23, 1<<26, 1<<29, 1<<30,
                (u64{1}<<34)-512, 41226470354-512, limit-512}) {
            for (int attempt = 0; attempt < 4; ++attempt) {
                u64 p = first;
                for (int k = 0; k < F::lanes; ++k) {
                    p = next_prime(p);
                    // 37a and its twist by 101 in the short models.
                    const u64 d = (k+attempt)%2 ? 101 : 1;
                    const Input curve{p, (p-(1296*d*d)%p)%p, (11664*d*d*d)%p};
                    probes[k] = Probe(curve, attempt);
                    ++p;
                }
                Evidence result;
                const bool used = compare(probes, result);
                if (first < 1327104) require(!used, "short table dispatch changed");
            }
        }
        // Each coefficient vanishing separately, ordinary twists and the
        // finite point (0,1) on y²=x³+x+1. Mix sizes within batches.
        for (int trial=0; trial<4; ++trial) {
            for (int k=0; k<F::lanes; ++k) {
                const u64 p = next_prime(k&1 ? 41226470000+k*1024ULL
                                             : 300000000+(k+trial)*100000000ULL);
                switch ((trial+k)%4) {
                    case 0: probes[k]=Probe({p,1,0}); break;
                    case 1: probes[k]=Probe({p,0,1}); break;
                    case 2: probes[k]=Probe({p,p-1,1}); break;
                    default: {
                        Probe point;
                        point.p=p;
                        point.a=point.y=point.r=1;
                        point.x=0;
                        probes[k]=point;
                    }
                }
            }
            Evidence result;
            compare(probes,result);
        }
        require(paired > 0, "no fast path observed");
        // One order-three point amongst ordinary lanes. On y^2=x^3+1
        // the tangent at (0,1) is horizontal, so 2Q=-Q and baby X repeats.
        auto& small = probes.back();
        small.a = small.x = 0;
        small.y = small.r = 1;
        Evidence result;
        require(!compare(probes, result) && !result.back().usable, "lost degenerate probe");
        infinity(100, 49);
        infinity(102, 50);
        std::cout << "lanes=" << F::lanes << " paired_batches=" << paired
                  << " fallback_batches=" << fallback << " checked_points=" << checked << '\n';
    }
};
}  // namespace

int main() {
    try {
        Checks<eight::Scalar>{}.run();
#ifdef __AVX512IFMA__
        Checks<eight::Ifma>{}.run();
#endif
    } catch (const std::exception& e) {
        std::cerr << "Hasse differential failed: " << e.what() << '\n';
        return 1;
    }
}
