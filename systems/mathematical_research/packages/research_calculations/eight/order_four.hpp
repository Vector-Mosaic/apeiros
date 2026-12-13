// Exact #E(F_p) modulo 4 on the current probe twist. See order_four.md.
// Field is the initialized scalar or eight-lane Hasse arithmetic. Its
// affine probe lies on this twist and its modulus is a prime 3<p<2^36.
#pragma once

#include <stdexcept>

namespace eight {

template<class Field>
inline typename Field::V order_four(const Field& e, int bits) {
    using V = typename Field::V;
    if (bits < 3 || bits > 36) throw std::invalid_argument("invalid order-four bit width");

    // In the quotient, x^3 = C*x + D. Get D from the affine probe.
    const V C = e.sub(V{},e.a);
    const V D = e.sub(e.mul(e.q.x,e.add(e.sq(e.q.x),e.a)),e.sq(e.q.y));

    // Initialize x raised to the first two bits, including zero prefixes.
    const V top = e.p>>(bits-2);
    const V cube = e.zero_mask(top^3);
    V a = (e.zero_mask(top)&e.one) | (cube&D);
    V b = (e.zero_mask(top^1)&e.one) | (cube&C);
    V c = e.zero_mask(top^2)&e.one;

    for (int i=bits-3; i>=0; --i) {
        // Square a+b*x+c*x^2, then multiply by x on the odd lanes.
        // At the next iteration a,c < 2p and b < 3p. Only the field
        // products consume loose residues, with both factors below 6p.
        const V x = a+e.mul(C,c), y = e.mul(D,c);
        const V u = e.sq(a)+e.mul(b+b,y);
        const V v = e.mul(b+b,x)+e.mul(c,y);
        const V w = e.sq(b)+e.mul(c,a+x);
        const V even = e.zero_mask((e.p>>i)&1);
        a = e.choose(even,u,e.mul(D,w));
        b = e.choose(even,v,u+e.mul(C,w));
        c = e.choose(even,w,v);
    }

    // H = x - x^p = alpha + beta*x + gamma*x^2. Multiplication by
    // Montgomery +/-1 also reduces each loose input to canonical form.
    const V minus_one = e.p-e.one;
    const V alpha = e.mul(a,minus_one);
    const V beta = e.sub(e.one,e.mul(b,e.one));
    const V gamma = e.mul(c,minus_one);
    const V U = e.add(alpha,e.mul(C,gamma));
    const V W = e.mul(D,gamma);
    const V T = e.add(e.mul(C,beta),W);

    // First-row cofactors of multiplication by H are Q, -M, L.
    // For a unique rational root r, L*r + M = 0 and L is nonzero.
    const V L = e.sub(e.sq(beta),e.mul(gamma,U));
    const V M = e.sub(e.mul(alpha,beta),e.mul(gamma,W));
    const V Q = e.sub(e.sq(U),e.mul(beta,T));
    const V norm = e.add(e.sub(e.mul(alpha,Q),e.mul(W,M)),e.mul(e.mul(D,beta),L));
    auto triple = [&](V x) { return e.add(x,e.twice(x)); };
    const V derivative = e.add(triple(e.sq(M)),e.mul(e.a,e.sq(L)));

    // H sums to zero over the roots. With that identity the quadratic
    // coefficient of Frobenius squared is c*(L-3*beta+2). The three
    // possible classes remain distinct even when c is zero.
    const V h = e.add(e.sub(L,triple(beta)),e.twice(e.one));
    const V none = e.zero_mask(h^minus_one);
    const V single = e.zero_mask(h);
    const V split = e.zero_mask(h^e.twice(e.one));
    const V discriminant = e.add(e.twice(e.twice(e.mul(e.a,e.sq(e.a)))),
                                 triple(triple(triple(e.sq(D)))));
    const V invalid = ~(none|single|split) | (single & e.zero_mask(L))
                    | e.add(alpha,e.twice(U)) | e.zero_mask(discriminant)
                    | e.zero_mask(e.p>>2) | e.zero_mask(e.p&1)
                    | (top>>2) | (e.q.z^e.one);
    if (e.any(invalid)) throw std::logic_error("invalid order-four probe or Frobenius class");

    // One Legendre symbol for the whole batch. A split cubic already
    // gives full rational 2-torsion, so its safe argument is one.
    const V argument = e.choose(split,e.one,e.choose(single,derivative,norm));
    const V chi = e.power(argument,(e.p-1)>>1,bits-1);
    const V positive = e.zero_mask(chi^e.one);
    const V negative = e.zero_mask(chi^minus_one);
    if (e.any(~(positive|negative))) throw std::logic_error("invalid order-four character");
    return (none & 1) | (((none & positive) | (single & negative)) & 2);
}

}  // namespace eight
