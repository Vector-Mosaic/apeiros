// Build this translation unit for fixed transport. Include the 320-bit
// Cartesian control so both share the same Fourier and chart routines.
#include "chart_fourier.cpp"
#include "chart_fixed_prepare.hpp"
#include <immintrin.h>
#include <memory>

// The Python driver calls this baseline probe before either numerical entry
// point. Keep the target in sync with the explicit ISA in chart_fixed.md.
extern "C" __attribute__((target("arch=x86-64"))) int chart_fixed_available() {
    return __builtin_cpu_supports("x86-64-v4") && __builtin_cpu_supports("avx512ifma");
}

namespace fixed_jet {
using namespace fixed_prepare;
using Vec = __m512i;
constexpr uint64_t mask=(uint64_t(1)<<52)-1;
constexpr int count=106;
constexpr size_t pack=8;
static_assert(sizeof(Complex)==64 && sizeof(Number)==32);

struct Digits { Vec d[4]; };
struct Pair { Digits x,y; };

inline Digits negative(const Digits &arg) {
    Digits out;
    Vec carry=_mm512_setzero_si512();
    for (int j=0; j<3; ++j) {
        Vec n=_mm512_sub_epi64(carry,arg.d[j]);
        out.d[j]=_mm512_and_si512(n,_mm512_set1_epi64(mask));
        carry=_mm512_maskz_srai_epi64(0xff,n,52);
    }
    out.d[3]=_mm512_sub_epi64(carry,arg.d[3]);
    return out;
}

// Multipliers remain constant throughout a row. Keeping -Im as a third
// multiplier lets all four real products use the same signed addition.
struct Coefficient {
    Digits x,y,minus_y;
    explicit Coefficient(const Pair &value):x(value.x),y(value.y),minus_y(negative(y)) {}
};

// x,y are signed Q180 with B=2^52 consecutive digits. Compute the upper
// five digits of a signed dot product mod B^8. Terms below B^3 are omitted
// with a bound of 6 B^3 per product. IFMA sees unsigned digits, so subtract
// sign(x) y B^4 and sign(y) x B^4. A difference of B in the highest digit
// vanishes in the 64-bit result word after the shift. See chart_fixed.md.
struct Accumulator {
    Vec a{},b{},c{},d{},e{};

    inline void add(const Digits &v,const Digits &w) {
        const auto &x=v.d, &y=w.d;
        a=_mm512_madd52hi_epu64(a,x[0],y[2]);
        a=_mm512_madd52hi_epu64(a,x[1],y[1]);
        a=_mm512_madd52hi_epu64(a,x[2],y[0]);
        a=_mm512_madd52lo_epu64(a,x[0],y[3]);
        b=_mm512_madd52hi_epu64(b,x[0],y[3]);
        a=_mm512_madd52lo_epu64(a,x[1],y[2]);
        b=_mm512_madd52hi_epu64(b,x[1],y[2]);
        a=_mm512_madd52lo_epu64(a,x[2],y[1]);
        b=_mm512_madd52hi_epu64(b,x[2],y[1]);
        a=_mm512_madd52lo_epu64(a,x[3],y[0]);
        b=_mm512_madd52hi_epu64(b,x[3],y[0]);
        b=_mm512_madd52lo_epu64(b,x[1],y[3]);
        c=_mm512_madd52hi_epu64(c,x[1],y[3]);
        b=_mm512_madd52lo_epu64(b,x[2],y[2]);
        c=_mm512_madd52hi_epu64(c,x[2],y[2]);
        b=_mm512_madd52lo_epu64(b,x[3],y[1]);
        c=_mm512_madd52hi_epu64(c,x[3],y[1]);
        c=_mm512_madd52lo_epu64(c,x[2],y[3]);
        d=_mm512_madd52hi_epu64(d,x[2],y[3]);
        c=_mm512_madd52lo_epu64(c,x[3],y[2]);
        d=_mm512_madd52hi_epu64(d,x[3],y[2]);
        d=_mm512_madd52lo_epu64(d,x[3],y[3]);
        e=_mm512_madd52hi_epu64(e,x[3],y[3]);
        auto sx=_mm512_movepi64_mask(x[3]);
        auto sy=_mm512_movepi64_mask(y[3]);
        b=_mm512_mask_sub_epi64(b,sx,b,y[0]);
        c=_mm512_mask_sub_epi64(c,sx,c,y[1]);
        d=_mm512_mask_sub_epi64(d,sx,d,y[2]);
        e=_mm512_mask_sub_epi64(e,sx,e,y[3]);
        b=_mm512_mask_sub_epi64(b,sy,b,x[0]);
        c=_mm512_mask_sub_epi64(c,sy,c,x[1]);
        d=_mm512_mask_sub_epi64(d,sy,d,x[2]);
        e=_mm512_mask_sub_epi64(e,sy,e,x[3]);
    }

    // Add x/2 or x before the single rounding of the whole expression.
    template<int shift>
    inline void inject(const Digits &v) {
        auto unit=_mm512_set1_epi64(int64_t(1)<<shift);
        const auto &x=v.d;
        a=_mm512_madd52lo_epu64(a,x[0],unit);
        b=_mm512_madd52hi_epu64(b,x[0],unit);
        b=_mm512_madd52lo_epu64(b,x[1],unit);
        c=_mm512_madd52hi_epu64(c,x[1],unit);
        c=_mm512_madd52lo_epu64(c,x[2],unit);
        d=_mm512_madd52hi_epu64(d,x[2],unit);
        d=_mm512_madd52lo_epu64(d,x[3],unit);
        e=_mm512_add_epi64(e,_mm512_maskz_srai_epi64(0xff,x[3],52-shift));
    }
    static inline Vec join(Vec lower,Vec upper) {
        return _mm512_add_epi64(_mm512_maskz_srai_epi64(0xff,lower,24),
                                 _mm512_maskz_slli_epi64(0xff,upper,28));
    }
    inline Digits finish() {
        // Q180 removes three digits and another 24 bits. join accounts
        // for the carry into upper when slicing this digit. Add it to
        // upper explicitly before extracting the next digit.
        Digits result;
        auto bits=_mm512_set1_epi64(mask);
        result.d[0]=_mm512_and_si512(join(a,b),bits);
        b=_mm512_add_epi64(b,_mm512_maskz_srai_epi64(0xff,a,52));
        result.d[1]=_mm512_and_si512(join(b,c),bits);
        c=_mm512_add_epi64(c,_mm512_maskz_srai_epi64(0xff,b,52));
        result.d[2]=_mm512_and_si512(join(c,d),bits);
        d=_mm512_add_epi64(d,_mm512_maskz_srai_epi64(0xff,c,52));
        result.d[3]=join(d,e);
        return result;
    }
};

struct Product {
    Accumulator real,imag;
    inline void add(const Pair &v,const Coefficient &w) {
        real.add(v.x,w.x);
        real.add(v.y,w.minus_y);
        imag.add(v.x,w.y);
        imag.add(v.y,w.x);
    }
    template<int shift>
    inline void inject(const Pair &v) {
        real.inject<shift>(v.x);
        imag.inject<shift>(v.y);
    }
    inline Pair result() { return {real.finish(),imag.finish()}; }
};

inline Pair get(const Complex *address, Vec offsets) {
    Pair v;
    for (int j=0; j<4; ++j) {
        v.x.d[j]=_mm512_mask_i64gather_epi64(_mm512_setzero_si512(),0xff,offsets,
                                             &address->re.d[j],8);
        v.y.d[j]=_mm512_mask_i64gather_epi64(_mm512_setzero_si512(),0xff,offsets,
                                             &address->im.d[j],8);
    }
    return v;
}

bool store(Byte *out,uint64_t &error,const uint64_t x[4][8],int lane) {
    // Floor(x * 2^-36 + 1/2) directly on signed digits. The absolute
    // residual only needs the low 36 bits. Sign-extend the upper word.
    const uint64_t a=x[0][lane],b=x[1][lane],c=x[2][lane],d=x[3][lane];
    auto signed_d=std::bit_cast<int64_t>(d);
    if (signed_d<-(int64_t(1)<<51) || signed_d>=(int64_t(1)<<51)) return false;
    constexpr uint64_t scale=uint64_t(1)<<36;
    uint64_t remainder=a&(scale-1);
    bool up=remainder>=scale/2;
    error+=up ? scale-remainder : remainder;
    uint64_t words[3]={(a>>36)|(b<<16),(b>>48)|(c<<4)|(d<<56),uint64_t(signed_d>>8)};
    if (up && !++words[0] && !++words[1]) ++words[2];
    std::memcpy(out,words,24);
    return true;
}

// Run eight independent rows per vector. Duplicate the last input lane
// only as padding, never counting or committing an extra wire.
bool transport(const Complex *charts,const Complex *coeff,const uint32_t *slots,
               int n,Byte *output) {
    alignas(64) uint64_t indices[8],offsets[8];
    for (int i=0; i<8; ++i) {
        int lane=std::min(i,n-1);
        indices[i]=uint64_t(slots[lane])*terms*8;
        offsets[i]=lane*4*8;
    }
    auto positions=_mm512_load_si512(indices);
    auto rows=_mm512_load_si512(offsets);
    Pair values[count]{};
    // First Horner evaluation, P(beta + u/2). Standard monomial order.
    Coefficient beta(get(coeff,rows));
    values[0]=get(charts+terms-1,positions);
    for (int j=terms-2; j>=0; --j) {
        for (int k=std::min(terms-1-j,count-1); k>0; --k) {
            Product sum;
            sum.add(values[k],beta);
            sum.inject<23>(values[k-1]);
            values[k]=sum.result();
        }
        Product sum;
        sum.add(values[0],beta);
        sum.inject<24>(get(charts+j,positions));
        values[0]=sum.result();
    }

    // For the second Horner evaluation, u=gamma*t/(1-d*t).
    // Degrees j+1..105 still hold the old polynomial. Set the jth
    // constant without modification, then propagate the new tail.
    Coefficient gamma(get(coeff+1,rows)),d(get(coeff+2,rows));
    for (int j=count-2; j>=0; --j) {
        Pair tail{};
        for (int k=j+1; k<count; ++k) {
            Product sum;
            sum.add(values[k],gamma);
            sum.add(tail,d);
            tail=sum.result();
            values[k]=tail;
        }
    }
    // Two linear solves supply the double denominator.
    for (int pass=0; pass<2; ++pass) {
        for (int k=1; k<count; ++k) {
            Product sum;
            sum.add(values[k-1],d);
            sum.inject<24>(values[k]);
            values[k]=sum.result();
        }
    }
    Coefficient lambda(get(coeff+3,rows));
    uint64_t error[8]{};
    for (int k=0; k<count; ++k) {
        Product sum;
        sum.add(values[k],lambda);
        Pair value=sum.result();
        alignas(64) uint64_t real[4][8],imag[4][8];
        for (int j=0; j<4; ++j) {
            _mm512_store_si512(real[j],value.x.d[j]);
            _mm512_store_si512(imag[j],value.y.d[j]);
        }
        for (int i=0; i<n; ++i) {
            auto p=output+i*output_size+48*k;
            if (!store(p,error[i],real,i) || !store(p+24,error[i],imag,i)) return false;
        }
    }
    for (int i=0; i<n; ++i) {
        // 2^-146 absolute transport allowance, plus exact Q144 rounding.
        uint64_t radius[3]={(error[i]<<12)+(uint64_t(1)<<46),0,0};
        std::memcpy(output+i*output_size+count*48,radius,sizeof(radius));
    }
    return true;
}

// Shared entry for real charts and independent edge fixtures.
int evaluate(const Complex *charts,size_t nc,const Byte *coords,size_t rows,Byte *output) {
    auto slots=std::make_unique_for_overwrite<uint32_t[]>(rows);
    auto coeff=std::make_unique_for_overwrite<Complex[]>(4*rows);
    bool bad=false;
    #pragma omp parallel reduction(||:bad)
    {
        Worker worker;
        #pragma omp for schedule(static)
        for (size_t i=0; i<rows; ++i) {
            auto data=coords+i*coordinates;
            std::memcpy(slots.get()+i,data,4);
            if (slots[i]>=nc || !worker.coordinates(data+4,coeff.get()+4*i)) bad=true;
        }
    }
    if (bad) return 6;
    #pragma omp parallel for schedule(static) reduction(||:bad)
    for (size_t i=0; i<rows; i+=pack) {
        int n=int(std::min(pack,rows-i));
        if (!transport(charts,coeff.get()+4*i,slots.get()+i,n,output+i*output_size)) bad=true;
    }
    return bad ? 7 : 0;
}

// The same cusp sample, spectrum and band routines as cartesian_jets.
// Keep their data as 320-bit balls through independent chart preparation.
int trial(const int *eta,const Cusp *sheets,int ns,const Band *bands,int nb,
          const Target *targets,int nc,const Byte *coords,size_t coord_bytes,
          Byte *output,size_t length,double *timing) {
    auto rows=length/output_size;
    if (ns<1 || ns>16 || nb<1 || nb>nc || nc>64512 || rows>64512 ||
        length%output_size || rows<size_t(nc) || coord_bytes!=rows*coordinates) return 1;
    for (int j=0; j<44; ++j)
        if (j<12 ? eta[j]<1 || eta[j]>90 : eta[j]<0 || eta[j]>=12) return 1;
    std::vector<int> offsets(ns+1);
    for (int i=0; i<ns; ++i) {
        const auto &s=sheets[i];
        if (slong(s.a)*s.d-slong(s.b)*s.c!=1 ||
            s.width!=period/std::gcd(slong(s.c)*s.c,slong(period))) return 2;
        offsets[i+1]=offsets[i]+density*s.width;
    }
    std::vector<std::vector<int>> members(nb);
    for (int j=0; j<nb; ++j) {
        const auto &b=bands[j];
        if (b.cusp<0 || b.cusp>=ns || b.level<0 || b.columns<1 || b.columns>5 ||
            b.last<1 || b.last>=density*sheets[b.cusp].width) return 3;
    }
    for (int i=0; i<nc; ++i) {
        auto t=targets[i];
        if (t.band<0 || t.band>=nb) return 3;
        auto &b=bands[t.band];
        if (t.position<0 || t.position>=sheets[b.cusp].width*b.columns) return 3;
        members[t.band].push_back(i);
    }
    for (auto &m:members) if (m.empty()) return 3;
    auto clock=Clock::now();
    auto record=[&](int i) {
        auto now=Clock::now();
        timing[i]=std::chrono::duration<double>(now-clock).count();
        clock=now;
    };
    V samples(offsets.back()), modes(offsets.back());
    #pragma omp parallel
    {
        Sample sample;
        #pragma omp for schedule(dynamic,8)
        for (int p=0; p<offsets.back(); ++p) {
            int i=int(std::upper_bound(offsets.begin(),offsets.end(),p)-offsets.begin())-1;
            sample.evaluate(samples[p],sheets[i],p-offsets[i],eta);
        }
    }
    record(0);
    #pragma omp parallel for schedule(dynamic)
    for (int i=0; i<ns; ++i) {
        int size=offsets[i+1]-offsets[i];
        auto values=modes[offsets[i]];
        acb_dft(values,samples[offsets[i]],size,prec);
        for (int j=0; j<size; ++j) acb_div_ui(values+j,values+j,size,prec);
    }
    record(1);
    V table(slong(nc)*terms);
    bool bad=false;
    #pragma omp parallel for schedule(dynamic) reduction(||:bad)
    for (int i=0; i<nb; ++i) {
        int k=bands[i].cusp;
        if (!build(bands[i],sheets[k].width,members[i],targets,modes[offsets[k]],table.p))
            bad=true;
    }
    if (bad) return 4;
    record(2);
    auto charts=std::make_unique_for_overwrite<Complex[]>(size_t(nc)*terms);
    #pragma omp parallel reduction(||:bad)
    {
        Worker worker;
        #pragma omp for schedule(static)
        for (int i=0; i<nc; ++i) {
            if (!worker.chart(table[i*terms],charts.get()+i*terms)) bad=true;
        }
    }
    if (bad) return 5;
    int result=evaluate(charts.get(),nc,coords,rows,output);
    record(3);
    return result;
}

} // namespace fixed_jet

extern "C" int cartesian_fixed(const int *eta,const Cusp *sheets,int ns,const Band *bands,int nb,
                               const Target *targets,int nc,const Byte *coords,size_t coord_bytes,
                               Byte *output,size_t length,double *timing) {
    try {
        return fixed_jet::trial(eta,sheets,ns,bands,nb,targets,nc,coords,coord_bytes,
                                output,length,timing);
    } catch (...) { return 8; }
}

// Synthetic test hook: ordinary monomial coefficients in exact signed Q180.
// Reject any representation outside the proof before reading the rows.
extern "C" int fixed_polynomials(const Byte *raw,size_t bytes,const Byte *coords,
                                  size_t coord_bytes,Byte *output,size_t length) {
    using namespace fixed_prepare;
    constexpr size_t chart_bytes=sizeof(Complex)*terms;
    const auto rows=length/output_size;
    size_t nc=bytes/chart_bytes;
    if (!nc || nc>rows || rows>64512 || length%output_size ||
        coord_bytes!=rows*coordinates || bytes%chart_bytes) return 1;
    try {
        auto charts=std::make_unique_for_overwrite<Complex[]>(nc*terms);
        std::memcpy(charts.get(),raw,bytes);
        for (size_t i=0; i<nc*terms; ++i) {
            auto &z=charts[i];
            for (auto p:{&z.re,&z.im}) {
                auto top=std::bit_cast<int64_t>(p->d[3]);
                constexpr int64_t limit=int64_t(1)<<42;
                const auto low=p->d[0]|p->d[1]|p->d[2];
                if (low>fixed_jet::mask || top>=limit || top< -limit ||
                    (top== -limit && !low)) return 2;
            }
        }
        return fixed_jet::evaluate(charts.get(),nc,coords,rows,output);
    } catch (...) { return 8; }
}
