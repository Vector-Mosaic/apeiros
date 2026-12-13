// Staging experiment. Native Cartesian chart derivatives and 106-term jets.
// See chart_fourier.md for the Fourier error charged outside these balls.
#include "chart_fourier_transport.hpp"
#include <algorithm>
#include <chrono>
#include <numeric>
#include <vector>
#include <flint/acb_dft.h>
#include <flint/acb_modular.h>

namespace {
constexpr slong prec=320;
constexpr int terms=180, density=96, period=90;
constexpr size_t coordinates=4+7*64, output_size=213*24;
using Clock = std::chrono::steady_clock;
using Byte = unsigned char;
static_assert(sizeof(int)==4 && std::endian::native==std::endian::little);

struct V {
    slong n;
    acb_ptr p;
    explicit V(slong length):n(length),p(_acb_vec_init(n)) {}
    V(const V&)=delete;
    ~V() { _acb_vec_clear(p,n); }
    acb_ptr operator[](slong j) { return p+j; }
};

struct R {
    arb_t v;
    R() { arb_init(v); }
    R(const R&)=delete;
    ~R() { arb_clear(v); }
};

struct Cusp { int a,b,c,d,width; };
struct Band { int cusp,level,columns,last; };
struct Target { int band,position; };
static_assert(sizeof(Cusp)==20 && sizeof(Band)==16 && sizeof(Target)==8);

// Each sample is the weight-two slash at x=j/96, y=1/4. The four
// 6-factor/2-factor quotients come from the Sturm-checked eta expansion.
struct Sample {
    V z{6}, eta{12};
    void evaluate(acb_ptr result,const Cusp &s,int j,const int *formula) {
        arb_set_ui(acb_realref(z[0]),j);
        arb_div_ui(acb_realref(z[0]),acb_realref(z[0]),density,prec);
        arb_one(acb_imagref(z[0]));
        arb_mul_2exp_si(acb_imagref(z[0]),acb_imagref(z[0]),-2);
        acb_mul_si(z[1],z[0],s.c,prec);
        acb_add_si(z[1],z[1],s.d,prec);
        acb_mul_si(z[2],z[0],s.a,prec);
        acb_add_si(z[2],z[2],s.b,prec);
        acb_div(z[2],z[2],z[1],prec);
        for (int k=0; k<12; ++k) {
            acb_mul_si(z[3],z[2],formula[k],prec);
            acb_modular_eta(eta[k],z[3],prec);
        }
        acb_zero(result);
        for (int k=0; k<4; ++k) {
            auto row=formula+12+8*k;
            acb_set(z[4],eta[row[0]]);
            for (int t=1; t<6; ++t) acb_mul(z[4],z[4],eta[row[t]],prec);
            acb_mul(z[5],eta[row[6]],eta[row[7]],prec);
            acb_div(z[4],z[4],z[5],prec);
            acb_add(result,result,z[4],prec);
        }
        acb_sqr(z[1],z[1],prec);
        acb_div(result,result,z[1],prec);
    }
};

// The DFT at height 1/4 stores attenuated coefficients. A band uses their
// shift to height Y. Multiplication by i*2*pi*n*Y/W advances from j! H_j
// to (j+1)! H_(j+1) in a single Fourier mode. Group n modulo W*columns
// before transforming all translates. Each requested chart is written once.
template<class Emit>
bool build(const Band &b,int width,const std::vector<int> &ids,const Target *targets,
           acb_srcptr expansion,Emit &emit,bool &rejected) {
    const int count=width*b.columns;
    R height, scale, bound, delta;
    arb_set_ui(height.v,5);
    arb_pow_ui(height.v,height.v,b.level,prec);
    arb_mul_2exp_si(height.v,height.v,-2*slong(b.level));
    arb_mul_ui(height.v,height.v,3897,prec);
    arb_div_ui(height.v,height.v,4000,prec);
    arb_mul_ui(delta.v,height.v,b.last,prec);
    arb_set_ui(bound.v,60*width);
    if (!arb_ge(delta.v,bound.v)) return false;
    V aux(3), folded(terms*count), values(count);
    auto base=aux[0], radial=aux[1], current=aux[2];
    arb_set_si(acb_realref(base),1-b.columns);
    arb_div_ui(acb_realref(base),acb_realref(base),b.columns,prec);
    arb_mul_2exp_si(acb_imagref(base),height.v,1);
    arb_one(delta.v);
    arb_mul_2exp_si(delta.v,delta.v,-1);
    arb_sub(acb_imagref(base),acb_imagref(base),delta.v,prec);
    acb_div_ui(base,base,width,prec);
    acb_exp_pi_i(base,base,prec);
    arb_const_pi(scale.v,prec);
    arb_mul_2exp_si(scale.v,scale.v,1);
    arb_mul(scale.v,scale.v,height.v,prec);
    arb_div_ui(scale.v,scale.v,width,prec);
    acb_set_arb(radial,height.v);
    for (int n=1; n<=b.last; ++n) {
        acb_mul(radial,radial,base,prec);
        acb_mul(current,expansion+n,radial,prec);
        arb_mul_ui(delta.v,scale.v,n,prec);
        for (int j=0; j<terms; ++j) {
            auto value=folded[j*count+n%count];
            acb_add(value,value,current,prec);
            if (j+1<terms) {
                acb_mul_arb(current,current,delta.v,prec);
                acb_mul_onei(current,current);
            }
        }
    }
    for (int j=0; j<terms; ++j) {
        acb_dft(values.p,folded[j*count],count,prec);
        for (int index:ids) {
            auto v=values[(count-targets[index].position)%count];
            if (!acb_is_finite(v)) return false;
            // Each value is valid only until the next DFT. A conversion
            // failure must not hide a later nonfinite Fourier result.
            if (!emit(index,j,v)) rejected=true;
        }
    }
    return true;
}

// The 320-bit control stores the factorial-weighted coefficients in the
// reverse order consumed by its convolution. Fixed transport instead
// supplies a checked, thread-local encoder in chart_fixed.cpp.
struct BallCharts {
    V charts;
    explicit BallCharts(int nc):charts(slong(nc)*terms) {}
    auto writer() const {
        return [out=charts.p](int index,int j,acb_srcptr v) {
            acb_set(out+index*terms+(terms-1-j),v);
            return true;
        };
    }
    int transport(int nc,const Byte *coords,size_t rows,Byte *output) {
        bool bad=false;
        #pragma omp parallel reduction(||:bad)
        {
            jet_transport::Worker worker;
            #pragma omp for schedule(static)
            for (size_t i=0; i<rows; ++i) {
                auto data=coords+i*coordinates;
                uint32_t slot;
                std::memcpy(&slot,data,4);
                if (slot>=unsigned(nc) ||
                    !worker.apply(data+4,charts[slot*terms],output+i*output_size)) bad=true;
            }
        }
        return bad ? 5 : 0;
    }
};

template<class Charts>
int generate(const int *eta,const Cusp *sheets,int ns,const Band *bands,int nb,
             const Target *targets,int nc,const Byte *coords,size_t coord_bytes,
             Byte *output,size_t length,double *timing) {
    if (ns<1 || ns>16 || nb<1 || nb>nc || nc>64512 || length%output_size ||
        length/output_size>64512 || length/output_size<size_t(nc) ||
        coord_bytes!=length/output_size*coordinates) return 1;
    for (int j=0; j<44; ++j)
        if (j<12 ? eta[j]<1 || eta[j]>90 : eta[j]<0 || eta[j]>=12) return 1;
    const auto rows=length/output_size;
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
        int count=offsets[i+1]-offsets[i];
        auto values=modes[offsets[i]];
        acb_dft(values,samples[offsets[i]],count,prec);
        for (int j=0; j<count; ++j) acb_div_ui(values+j,values+j,count,prec);
    }
    record(1);
    Charts charts(nc);
    bool bad=false,rejected=false;
    #pragma omp parallel reduction(||:bad,rejected)
    {
        auto emit=charts.writer();
        #pragma omp for schedule(dynamic)
        for (int i=0; i<nb; ++i) {
            int k=bands[i].cusp;
            if (!build(bands[i],sheets[k].width,members[i],targets,modes[offsets[k]],emit,rejected))
                bad=true;
        }
    }
    if (bad) return 4;
    if (rejected) return 5;
    record(2); // horizontal, including all checks and storage of chart coefficients
    int result=charts.transport(nc,coords,rows,output);
    record(3);
    return result;
}
} // namespace

extern "C" int cartesian_jets(const int *eta,const Cusp *sheets,int ns,const Band *bands,int nb,
                              const Target *targets,int nc,const Byte *coords,size_t coord_bytes,
                              Byte *output,size_t length,double *timing) {
    try {
        return generate<BallCharts>(eta,sheets,ns,bands,nb,targets,nc,coords,coord_bytes,
                                    output,length,timing);
    } catch (...) { return 6; }
}
