// Exact #E(F_p) modulo 3 on the current probe twist, in ordinary integers.
// See order_three.md for the tangent identity and fixed-line cases.
#pragma once

#include <stdexcept>

namespace eight {

template<class Field>
inline typename Field::V order_three(const Field& e, int bits) {
    using V = typename Field::V;
    if (bits < 3 || bits > 36) throw std::logic_error("invalid order-three bit width");
    const V p = e.p, a = e.a;
    const V b = e.sub(e.sq(e.q.y),e.mul(e.q.x,e.add(e.sq(e.q.x),a)));
    auto triple = [&](V x) { return e.add(x,e.twice(x)); };
    const V a3 = triple(a), a9 = triple(a3), b27 = triple(triple(triple(b)));
    const V b54 = e.twice(b27);
    const V aa = e.sq(a);
    const V discriminant = e.add(e.mul(4*a,aa),e.mul(b,b27));

    // Use z = 3X. The four 3-torsion lines have z^4 = c0+c1*z+c2*z^2.
    const V c0 = triple(triple(triple(aa)));
    const V c1 = e.sub(V{},e.twice(b54));
    const V c2 = e.sub(V{},e.twice(a9));
    struct Poly { V r, s, t, u; };
    const Poly z{V{},e.one,V{},V{}};

    // All products return canonical Montgomery residues. Delay all
    // reductions of sums inside the powering loop. The degree-six
    // term contributes c2*h6 to degree 4 before the last step.
    auto reduce = [&](V h0,V h1,V h2,V h3,V h4,V h5,V h6) {
        h4 += e.mul(c2,h6);
        return Poly{h0 + e.mul(c0,h4),
                    h1 + e.mul(c1,h4) + e.mul(c0,h5),
                    h2 + e.mul(c2,h4) + e.mul(c1,h5) + e.mul(c0,h6),
                    h3 + e.mul(c2,h5) + e.mul(c1,h6)};
    };
    auto square = [&](const Poly& x) {
        return reduce(e.sq(x.r), 2*e.mul(x.r,x.s), e.sq(x.s)+2*e.mul(x.r,x.t),
                      2*(e.mul(x.r,x.u)+e.mul(x.s,x.t)), e.sq(x.t)+2*e.mul(x.s,x.u),
                      2*e.mul(x.t,x.u), e.sq(x.u));
    };
    auto shift = [&](const Poly& x) {
        return Poly{e.mul(c0,x.u), x.r+e.mul(c1,x.u), x.s+e.mul(c2,x.u), x.t};
    };

    // H = z^((p-1)/2). The leading bit may vary across lanes.
    Poly h{e.one,V{},V{},V{}};
    for (int i = bits-1; i > 0; --i) {
        const Poly v = square(h), w = shift(v);
        const V even = e.zero_mask((p >> i) & 1);
        h = {e.choose(even,v.r,w.r),e.choose(even,v.s,w.s),
             e.choose(even,v.t,w.t),e.choose(even,v.u,w.u)};
    }

    // Coefficients below 8p fit below 2^39. A wrapped subtraction
    // therefore has its most significant bit set.
    auto canonical = [&](V x) {
        for (int i = 2; i >= 0; --i) {
            const V d = x - (p << i);
            x = e.choose(e.zero_mask(d >> 63),d,x);
        }
        return x;
    };
    auto norm = [&](const Poly& x) {
        return Poly{canonical(x.r),canonical(x.s),canonical(x.t),canonical(x.u)};
    };
    auto product = [&](const Poly& x, const Poly& y) {
        return reduce(e.mul(x.r,y.r), e.mul(x.r,y.s)+e.mul(x.s,y.r),
                      e.mul(x.r,y.t)+e.mul(x.s,y.s)+e.mul(x.t,y.r),
                      e.mul(x.r,y.u)+e.mul(x.s,y.t)+e.mul(x.t,y.s)+e.mul(x.u,y.r),
                      e.mul(x.s,y.u)+e.mul(x.t,y.t)+e.mul(x.u,y.s),
                      e.mul(x.t,y.u)+e.mul(x.u,y.t), e.mul(x.u,y.u));
    };
    auto plus = [&](const Poly& x, const Poly& y) {
        return Poly{e.add(x.r,y.r),e.add(x.s,y.s),e.add(x.t,y.t),e.add(x.u,y.u)};
    };
    auto minus = [&](const Poly& x, const Poly& y) {
        return Poly{e.sub(x.r,y.r),e.sub(x.s,y.s),e.sub(x.t,y.t),e.sub(x.u,y.u)};
    };
    auto scale = [&](V k, const Poly& x) {
        return Poly{e.mul(k,x.r),e.mul(k,x.s),e.mul(k,x.t),e.mul(k,x.u)};
    };
    auto same = [&](const Poly& x, const Poly& y) {
        return e.zero_mask((x.r^y.r) | (x.s^y.s) | (x.t^y.t) | (x.u^y.u));
    };

    // w = z^p = z*H^2. Frobenius fixes the coefficients, so
    // z^(p^2) = w(w(z)). No second polynomial exponentiation.
    const Poly w = norm(shift(square(h)));
    const Poly ww = norm(square(w));
    const Poly www = product(w,ww);
    Poly second = plus(plus(scale(w.s,w),scale(w.t,ww)),scale(w.u,www));
    second.r = e.add(second.r,w.r);

    // U = (w-z)^2*second - (w+z)*(zw+9a) - 54b.
    const Poly zw = norm(shift(w));
    Poly d = minus(ww,plus(zw,zw));
    d.t = e.add(d.t,e.one);
    const Poly term = plus(norm(shift(plus(ww,zw))),scale(a9,plus(w,z)));
    Poly u = minus(norm(product(d,second)),term);
    u.r = e.sub(u.r,b54);

    // Compare 2zHU with both signs of 3(z^2+3a)(w^2+3a).
    const Poly half = norm(shift(product(h,u)));
    const Poly lhs = plus(half,half);
    Poly g = ww;
    g.r = e.add(g.r,a3);
    const Poly base = plus(norm(shift(shift(g))),scale(a3,g));
    const Poly rhs = plus(base,plus(base,base));
    const V positive = same(lhs,rhs);
    const V negative = same(lhs,minus(Poly{},rhs));

    // Tr(pi)=0 iff pi^2 fixes every line and pi does not. This
    // separates a zero trace from both scalar Frobenius actions.
    const V fixed = same(w,z), fixed_twice = same(second,z);
    const V zero = fixed_twice & ~fixed;
    const V residue = p % 3;
    const V invalid = (positive & negative) | ((positive | negative) ^ ~zero)
                    | (fixed & ~fixed_twice) | e.zero_mask(discriminant)
                    | e.zero_mask(residue) | e.zero_mask(p & 1)
                    | (p >> bits) | (e.q.z ^ e.one);
    if (e.any(invalid)) throw std::logic_error("invalid order-three probe or Frobenius identity");
    // N = p+1-tr(pi). A positive match says p*tr(pi) = 1 mod 3.
    const V split = e.zero_mask(residue ^ 1);
    return (positive & 1) | (((zero & split) | (negative & ~split)) & 2);
}

}  // namespace eight
