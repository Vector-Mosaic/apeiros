// Independent physical-row checker for the 13- and 106-complex center
// tables. No transforms, selector products or SIMD arithmetic from the
// performance kernel are used here.
#pragma once

#include <array>
#include <bit>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <gmp.h>
#include <memory>
#include <new>
#include <type_traits>
#include <unordered_map>
#include <utility>
#include <vector>

namespace tensor_oracle {
constexpr size_t plane = 12*84, rows = 8*8*plane, signs = 8+8+12+84, strip = 8*84;
static_assert(GMP_NUMB_BITS==64 && std::endian::native==std::endian::little);

inline bool valid(const int8_t *pattern) {
    constexpr int width[] = {8,8,12,84};
    constexpr int expected[] = {4,6,10,82};
    for (int axis=0; axis<4; ++axis) {
        int nonzero=0;
        for (int j=0; j<width[axis]; ++j,++pattern) {
            if (*pattern>1 || *pattern<-1) return false;
            if (*pattern) ++nonzero;
        }
        if (nonzero!=expected[axis]) return false;
    }
    return true;
}

inline bool permutation(const uint16_t *inverse) {
    std::vector<uint8_t> seen(rows);
    for (size_t i=0; i<rows; ++i)
        if (inverse[i]>=rows || seen[inverse[i]]++) return false;
    return true;
}

// Group by the full masks at (2,11), then 7. Keep the entire signs and
// all occurrences at 83. No canonical sign convention or expected mask
// catalogue is assumed beyond the checked signed supports.
inline uint64_t key(const int8_t *v) {
    uint64_t x=0;
    for (int i=0; i<8; ++i) x=4*x+v[i]+1;
    for (int i=16; i<28; ++i) x=4*x+v[i]+1;
    for (int i=8; i<16; ++i) x=4*x+v[i]+1;
    return x;
}

using Branch = std::vector<std::vector<size_t>>;
inline std::vector<Branch> group(const uint64_t *keys,size_t count) {
    std::vector<Branch> branches;
    std::unordered_map<uint64_t,size_t> parents;
    std::unordered_map<uint64_t,std::pair<size_t,size_t>> groups;
    for (size_t p=0; p<count; ++p) {
        auto [entry,fresh]=groups.try_emplace(keys[p]);
        if (fresh) {
            auto [parent,first]=parents.try_emplace(keys[p]>>16,branches.size());
            if (first) branches.emplace_back();
            auto &branch=branches[parent->second];
            entry->second={parent->second,branch.size()};
            branch.emplace_back();
        }
        auto [i,j]=entry->second;
        branches[i][j].push_back(p);
    }
    return branches;
}

// B = 2^192. Each group of N signed Q144 components is one GMP residue
// sum x_j B^j mod B^N. Toggle the high bit of every digit and subtract
// the bias to encode. GMP propagates carries across the entire residue.
// Every final component has magnitude < 19680*2^174 < 2^189. Adding
// the bias back thus yields ordinary base-B digits in [0,B), even when
// intermediate limbs wrapped. Components need no carries between groups.
template<size_t N>
struct Packed {
    static constexpr size_t limbs=3*N;
    static constexpr mp_limb_t top=mp_limb_t(1)<<63;
    static constexpr auto bias=[] {
        std::array<mp_limb_t,limbs> x{};
        for (size_t k=2; k<limbs; k+=3) x[k]=top;
        return x;
    }();
    mp_limb_t word[limbs];

    bool decode(const uint8_t *wire) {
        std::memcpy(word,wire,sizeof(word));
        constexpr mp_limb_t high=mp_limb_t(1)<<(174-128);
        for (size_t k=2; k<limbs; k+=3) {
            auto &v=word[k];
            if (v>=high && (v < -high || (v == -high && !(word[k-1]|word[k-2]))))
                return false;
            v^=top;
        }
        mpn_sub_n(word,word,bias.data(),limbs);
        return true;
    }

    void add(const Packed &row,int sign) {
        if (sign>0) mpn_add_n(word,word,row.word,limbs);
        if (sign<0) mpn_sub_n(word,word,row.word,limbs);
    }

    void encode() {
        mpn_add_n(word,word,bias.data(),limbs);
        for (size_t k=2; k<limbs; k+=3) word[k]^=top;
    }
};

// The radius travels as a separate unsigned contraction. Each nonzero
// factor contributes with absolute weight 1, including negative factors.
// The maximum is 19680*(2^64-1) < 2^79 in units of 2^-192.
struct Radius {
    __uint128_t sum;
    void add(const Radius &row,int sign) {
        if (sign) sum+=row.sum;
    }
};

template<class Value>
struct Scratch {
    Value partial[strip], line[84];
};

// A direct product of masks at the dyadic and 11 coordinates leaves the
// 7 and 83 coordinates free. The 7 sum then leaves one 84-entry line.
// Each output group has one writer regardless of the pattern order.
template<class Value,class Store>
bool contract(const Value *flat,const Branch &branch,const int8_t *patterns,
              std::unique_ptr<Scratch<Value>> &scratch,Store store) {
    // Allocate on a worker's first assigned branch and reuse across its
    // remaining branches. A failed allocation cannot throw across OpenMP.
    if (!scratch) scratch.reset(new(std::nothrow) Scratch<Value>);
    if (!scratch) return false;
    auto &[partial,line]=*scratch;
    std::memset(partial,0,sizeof(partial));
    const auto *axis=patterns+signs*branch.front().front();
    for (size_t a=0; a<8; ++a)
        for (size_t c=0; c<12; ++c) {
            int sign=axis[a]*axis[16+c];
            if (!sign) continue;
            const auto *base=flat+strip*(12*a+c);
            for (size_t i=0; i<strip; ++i) partial[i].add(base[i],sign);
        }
    for (const auto &indices:branch) {
        const auto *seven=patterns+signs*indices.front()+8;
        std::memset(line,0,sizeof(line));
        for (size_t b=0; b<8; ++b)
            if (seven[b])
                for (size_t d=0; d<84; ++d)
                    line[d].add(partial[b*84+d],seven[b]);
        for (size_t p:indices) {
            const auto *last=patterns+signs*p+28;
            Value result{};
            for (size_t d=0; d<84; ++d) result.add(line[d],last[d]);
            store(p,result);
        }
    }
    return true;
}

template<size_t Coefficients,bool verify=false>
int check(const uint8_t *wire,size_t bytes,const uint16_t *inverse,
          const int8_t *patterns,size_t count,
          std::conditional_t<verify,const uint8_t,uint8_t> *matrix,size_t length,
          const uint64_t *radii,uint64_t *sums) {
    static_assert(Coefficients==13 || Coefficients==106);
    constexpr bool full=Coefficients==106;
    static_assert(!verify || full);
    // Four groups of 53 real components keep the 106-complex branch
    // scratch below 1 MiB and expose independent work even for one prefix.
    constexpr size_t groups=full ? 4 : 1, stride=48*Coefficients;
    using Block=Packed<2*Coefficients/groups>;
    static_assert(groups*sizeof(Block)==stride);
    if (!wire || !inverse || !patterns || !matrix || !count ||
        (full && (!radii || !sums)) || bytes!=rows*stride ||
        length%stride || length/stride!=count) return 1;
    if constexpr (verify) {
        // The only writable argument must not overlap the retained file.
        // The checked matrix length bounds the smaller sums extent.
        const auto start=reinterpret_cast<uintptr_t>(matrix);
        const auto destination=reinterpret_cast<uintptr_t>(sums);
        if (destination>=start ? destination-start<length
                               : start-destination<2*count*sizeof(*sums)) return 1;
    }
    try {
        if (!permutation(inverse)) return 2;
        auto keys=std::make_unique_for_overwrite<uint64_t[]>(count);
        bool bad=false;
        #pragma omp parallel for schedule(static) reduction(||:bad)
        for (size_t p=0; p<count; ++p) {
            const auto *v=patterns+p*signs;
            if (!valid(v)) bad=true;
            else keys[p]=key(v);
        }
        if (bad) return 3;
        const auto branches=group(keys.get(),count);
        auto flat=std::make_unique_for_overwrite<Block[]>(groups*rows);
        std::unique_ptr<Radius[]> errors;
        if constexpr (full) errors=std::make_unique_for_overwrite<Radius[]>(rows);
        // Map the canonical (2,7,11,83) positions to actual wire records
        // through the independent CRT inverse. Store each component group
        // in (2,11,7,83) order. Validate even rows unused by any selector.
        #pragma omp parallel for schedule(static) reduction(||:bad)
        for (size_t i=0; i<rows; ++i) {
            const size_t a=i/(12*strip), c=i/strip%12, b=i/84%8, d=i%84;
            const size_t raw=inverse[((8*a+b)*12+c)*84+d];
            for (size_t j=0; j<groups; ++j)
                if (!flat[j*rows+i].decode(wire+stride*raw+sizeof(Block)*j)) bad=true;
            if constexpr (full) errors[i].sum=radii[raw];
        }
        if (bad) return 4;
        const size_t jobs=branches.size()*(groups+full);
        bool mismatch=false;
        #pragma omp parallel reduction(||:bad,mismatch)
        {
            std::unique_ptr<Scratch<Block>> values;
            std::unique_ptr<Scratch<Radius>> bounds;
            #pragma omp for schedule(dynamic)
            for (size_t i=0; i<jobs; ++i) {
                const auto &branch=branches[i%branches.size()];
                const size_t j=i/branches.size();
                if constexpr (full) {
                    if (j==groups) {
                        auto save=[&](size_t p,const Radius &r) {
                            sums[2*p]=uint64_t(r.sum);
                            sums[2*p+1]=uint64_t(r.sum>>64);
                        };
                        if (!contract(errors.get(),branch,patterns,bounds,save)) bad=true;
                        continue;
                    }
                }
                auto save=[&](size_t p,Block &value) {
                    // Reuse the private GMP result for the wire encoding.
                    // Check all jobs even after a mismatch so every radius
                    // and every later selector is still accounted for.
                    value.encode();
                    auto *at=matrix+p*stride+j*sizeof(Block);
                    if constexpr (verify) {
                        if (std::memcmp(at,value.word,sizeof(Block))) mismatch=true;
                    } else {
                        std::memcpy(at,value.word,sizeof(Block));
                    }
                };
                if (!contract(flat.get()+j*rows,branch,patterns,values,save)) bad=true;
            }
        }
        return bad ? 5 : mismatch ? 6 : 0;
    } catch (...) { return 5; }
}
} // namespace tensor_oracle

#ifdef VM_FULL_TENSOR_ORACLE
// One 5088-byte signed row and one unsigned (low,high) pair per pattern.
// radii contains one Q192 numerator per physical wire row in wire order.
extern "C" int c90_full_oracle(const uint8_t *wire,size_t bytes,const uint16_t *inverse,
                               const int8_t *patterns,size_t count,uint8_t *output,size_t length,
                               const uint64_t *radii,uint64_t *sums) {
    return tensor_oracle::check<106>(wire,bytes,inverse,patterns,count,output,length,radii,sums);
}

// Read-only comparison with the complete signed matrix. Code 6 indicates
// a coefficient mismatch with all radius sums returned, codes 1..5 retain
// the input and resource failure meanings of c90_full_oracle.
extern "C" int c90_verify_oracle(const uint8_t *wire,size_t bytes,const uint16_t *inverse,
                                 const int8_t *patterns,size_t count,const uint8_t *expected,
                                 size_t length,const uint64_t *radii,uint64_t *sums) {
    return tensor_oracle::check<106,true>(wire,bytes,inverse,patterns,count,expected,length,radii,sums);
}
#endif
