#include "hasse.hpp"

namespace eight {
void resolve_ifma(const Input* in, int32_t* result, u64& retries) {
#ifdef __AVX512IFMA__
    Probe points[8];
    Witnesses evidence[8];
    for (int i = 0; i < 8; ++i) points[i] = Probe(in[i]);
    Hasse<Ifma>{}.resolve(points, evidence);
    for (int i = 0; i < 8; ++i) result[i] = finish(in[i], evidence[i], retries);
#else
    (void)in;
    (void)result;
    (void)retries;
    throw std::runtime_error("this build has no AVX-512 IFMA kernel");
#endif
}
}  // namespace eight
