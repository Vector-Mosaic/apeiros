// Build reusable prime coefficients for an integer polynomial. See arithmetic.md.
#include "arithmetic.hpp"

#include <exception>
#include <iostream>
#include <omp.h>

using namespace research::arithmetic;

int main(int argc, char** argv) try {
    if (argc < 5) throw std::invalid_argument(
        "usage: characters (horner|differences) first end c0 [c1 ...]");
    const std::string_view method(argv[1]);
    if (method != "horner" && method != "differences")
        throw std::invalid_argument("unknown character method");
    const u64 first = decimal<u64>(argv[2]), end = decimal<u64>(argv[3]);
    if (first < 3 || first >= end)
        throw std::invalid_argument("need a nonempty label interval with first >= 3");
    std::vector<i64> coefficients;
    for (int i = 4; i < argc; ++i) coefficients.push_back(decimal<i64>(argv[i]));

    const PrimeRange range(first, end);
    const auto primes = range.labels();
    std::vector<i64> sums(primes.size());
    std::exception_ptr failure;
    int threads = 1;
    const int team = int(std::max<u64>(1, std::min<u64>(primes.size(), omp_get_max_threads())));
    #pragma omp parallel for schedule(dynamic) num_threads(team)
    for (std::size_t i = 0; i < primes.size(); ++i) {
        try {
            if (!i) threads = omp_get_num_threads();
            const u32 p = primes[i];
            const PrimeField field(p);
            const QuadraticCharacter chi(field);
            const Polynomial f(field, coefficients);
            i64 sum = 0;
            if (method == "horner") {
                for (u32 x = 0; x < p; ++x) sum += chi(f(x));
            } else {
                f.scan(0, p, [&](u32 y) { sum += chi(y); });
            }
            sums[i] = sum;
        } catch (...) {
            #pragma omp critical(character_error)
            {
                if (!failure) failure = std::current_exception();
            }
        }
    }
    if (failure) std::rethrow_exception(failure);
    u64 evaluations = 0;
    for (std::size_t i = 0; i < primes.size(); ++i) {
        std::cout << primes[i] << ' ' << sums[i] << '\n';
        evaluations += primes[i];
    }
    if (!std::cout.flush()) throw std::runtime_error("coefficient output failed");
    std::cerr << "primes=" << primes.size() << " evaluations=" << evaluations
              << " threads=" << threads << '\n';
    return 0;
} catch (const std::exception& e) {
    std::cerr << "character sum failed: " << e.what() << '\n';
    return 1;
}
