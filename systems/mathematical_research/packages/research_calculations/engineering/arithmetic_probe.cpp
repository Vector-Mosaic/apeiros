// Staging-only interface for differential controls on reusable components.
#include "arithmetic_exact.hpp"

#include <iostream>

using namespace research::arithmetic;

int main(int argc, char** argv) try {
    const auto cmd = std::string_view(argc > 1 ? argv[1] : "");
    if (cmd == "mod" && argc == 2) {
        u64 m, x, e;
        u32 a, b;
        i64 signed_x;
        while (std::cin >> m >> a >> b >> signed_x >> x >> e) {
            const Modulus ring(m);
            const auto inv = ring.inverse(a);
            std::cout << ring.normalize(signed_x) << ' ' << ring.reduce(x)
                      << ' ' << ring.add(a,b) << ' ' << ring.sub(a,b)
                      << ' ' << ring.mul(a,b) << ' ' << ring.power(a,e)
                      << ' ' << (inv ? i64(*inv) : -1) << '\n';
        }
        if (!std::cin.eof()) throw std::invalid_argument("bad modular probe");
    } else if (cmd == "field" && argc == 3) {
        const PrimeField field(decimal<u64>(argv[2]));
        std::cout << field.value() << '\n';
    } else if ((cmd == "primes" || cmd == "reload") && argc == 4) {
        const PrimeRange labels(decimal<u64>(argv[2]), decimal<u64>(argv[3]));
        if (cmd == "primes") {
            for (u32 p : labels.labels()) std::cout << p << '\n';
        } else {
            const auto coefficients = labels.read_coefficients(std::cin);
            for (i64 v : coefficients) std::cout << v << '\n';
        }
    } else if (cmd == "divisors" && argc == 3) {
        const auto table = multiplicative_table(decimal<u32>(argv[2]), [](u32 p, unsigned e, u32 pk) {
            // sigma(p^e) = (p^(e+1)-1)/(p-1).
            if (pk < p || !e) throw std::logic_error("invalid prime power");
            return i64((u64(pk)*p - 1)/(p-1));
        });
        for (auto v : table) std::cout << v << '\n';
    } else if (cmd == "overflow" && argc == 2) {
        multiplicative_table(6, [](u32, unsigned, u32) { return INT64_MAX; });
    } else if (cmd == "root" && argc == 4) {
        const auto q = rational_root(mpz_class(argv[2],10), mpz_class(argv[3],10));
        if (q) std::cout << q->get_num().get_str() << ' ' << q->get_den().get_str() << '\n';
        else std::cout << "none\n";
    } else if (cmd == "scan" && argc == 5) {
        const i64 coeff[] = {-1, INT64_MIN, 19, 0, INT64_MAX};
        const Polynomial f(Modulus(decimal<u64>(argv[2])), coeff);
        f.scan(decimal<i64>(argv[3]), decimal<u64>(argv[4]),
               [](u32 v) { std::cout << v << '\n'; });
    } else if (cmd == "masks" && argc == 4) {
        const ResidueMask a(Modulus(12), [](u32 x) { return x % 3 != 1; });
        const ResidueMask b(Modulus(70), [](u32 x) { return x < 39 || x == 69; });
        const ResidueMask* masks[] = {&a, &b};
        visit_congruent(decimal<i64>(argv[2]), decimal<i64>(argv[3]), masks,
                        [](i64 x) { std::cout << x << '\n'; });
    } else {
        throw std::invalid_argument("bad probe command");
    }
    return 0;
} catch (const std::exception& e) {
    std::cerr << "probe failed: " << e.what() << '\n';
    return 1;
}
