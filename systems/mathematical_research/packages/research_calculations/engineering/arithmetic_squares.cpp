// Adapt this example for a bounded rational search. See arithmetic.md.
#include "arithmetic_exact.hpp"

#include <exception>
#include <iostream>
#include <omp.h>

using namespace research::arithmetic;

namespace {
mpz_class integer(std::string_view text) {
    auto digits = text;
    if (digits.starts_with('-')) digits.remove_prefix(1);
    if (digits.empty() || digits.find_first_not_of("0123456789") != std::string_view::npos)
        throw std::invalid_argument("expected a decimal integer");
    return mpz_class(std::string(text), 10);
}
}

int main(int argc, char** argv) try {
    if (argc < 8) throw std::invalid_argument(
        "usage: squares (direct|small|sieve) a_first a_end b_first b_end scale c0 [c1 ...]");
    const std::string_view method(argv[1]);
    const i64 first = decimal<i64>(argv[2]), end = decimal<i64>(argv[3]);
    const u64 b_first = decimal<u64>(argv[4]), b_end = decimal<u64>(argv[5]);
    const u64 width = u64(end) - u64(first);
    if (first >= end || !b_first || b_first >= b_end || b_end-b_first > UINT64_MAX/width)
        throw std::invalid_argument("need a nonempty rectangle of at most 2^64-1 pairs and b > 0");

    const u32 periods[] = {64, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37, 41};
    std::span<const u32> chosen(periods);
    if (method == "direct") chosen = {};
    else if (method == "small") chosen = chosen.first(4);
    else if (method != "sieve") throw std::invalid_argument("unknown square search method");
    std::vector<mpz_class> coefficients;
    for (int j = 7; j < argc; ++j) coefficients.push_back(integer(argv[j]));
    const SquareSearch search(std::move(coefficients), integer(argv[6]), chosen);

    std::exception_ptr failure;
    SquareCounts total;
    int threads = 1;
    // Keep only one denominator's output per worker. An error invalidates
    // the whole output, even when some earlier rows have already been written.
    const u64 rows = b_end - b_first;
    const int team = int(std::min<u64>(rows, omp_get_max_threads()));
    #pragma omp parallel for ordered schedule(dynamic,1) num_threads(team)
    for (u64 index = 0; index < rows; ++index) {
        const u64 b = b_first + index;
        SquareCounts counts;
        std::string output;
        std::exception_ptr error;
        try {
            counts = search.row(b, first, end, [&](i64 a, const mpq_class& y) {
                output += std::to_string(a) + " " + std::to_string(b) + " " +
                          y.get_num().get_str() + " " + y.get_den().get_str() + "\n";
            });
        } catch (...) { error = std::current_exception(); }
        #pragma omp ordered
        {
            if (error && !failure) failure = error;
            if (!failure) {
                threads = omp_get_num_threads();
                std::cout << output;
                total.candidates += counts.candidates;
                total.tested += counts.tested;
                total.hits += counts.hits;
            }
        }
    }
    if (failure) std::rethrow_exception(failure);
    if (!std::cout.flush()) throw std::runtime_error("witness output failed");
    std::cerr << "pairs=" << width * (b_end-b_first) << " candidates=" << total.candidates
              << " tested=" << total.tested << " hits=" << total.hits
              << " threads=" << threads << '\n';
    return 0;
} catch (const std::exception& e) {
    std::cerr << "square search failed: " << e.what() << '\n';
    return 1;
}
