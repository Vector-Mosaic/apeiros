# Order of a probe twist modulo three

[order_three.hpp](order_three.hpp) computes the ordinary residue
\(N=\#E(\mathbf F_p)\bmod 3\) for the current probe model
\(E:y^2=f(x)=x^3+ax+b\). This is the model on which the
[Hasse search](hasse.md) multiplies its point. Apply the quadratic
character when converting the resulting trace back to the input curve.
In particular, do not twist this residue a second time. Combining it with
the [same model's order modulo four](order_four.md) determines a single
class modulo twelve.

The caller supplies good primes \(3<p<2^{36}\), their common maximum
bit width, the Montgomery field parameters, \(a\) and an affine point
\(q\) in canonical field representation. We recover
\(b=q_y^2-q_x(q_x^2+a)\). The routine checks the width, oddness,
nondivisibility by three, \(q_z=1\), the nonzero discriminant factor
\(4a^3+27b^2\), and the identities below. Prime generation and Montgomery
initialization belong to the caller. The argument allows \(a=0\), \(b=0\),
a probe abscissa of zero, distinct primes of different widths, and any
rational torsion structure on the good model.

## Why one power suffices

The input to Schoof's congruence is the action of \(p\)-power Frobenius
\(\pi\) on the two-dimensional space \(E[3]\) over \(\mathbf F_3\).
Its determinant is \(p\bmod3\), and if \(t\) is its trace then
\[
 \pi^2-t\pi+pI=0,\qquad N\equiv 1+p-t\pmod3.
\]
See [Sutherland, Theorems 6.1 and 6.20](https://ocw.mit.edu/courses/18-783-elliptic-curves-fall-2025/resources/mit18_783_f25_lec06_pdf/),
[Theorem 7.3](https://ocw.mit.edu/courses/18-783-elliptic-curves-fall-2025/resources/mit18_783_f25_lec07_pdf/)
and [the restriction to torsion in Section 8.2](https://ocw.mit.edu/courses/18-783-elliptic-curves-fall-2025/mit18_783_f25_lec_full.pdf#page=93).
The rest of the calculation uses the tangent at points of order three.

For any nonzero \(P=(x,y)\in E[3]\), \(y\ne0\) and \(2P=-P\).
Hence the slope \(\lambda=(3x^2+a)/(2y)\) at \(P\) satisfies
\(\lambda^2-2x=x\). Set \(z=3x\). Squaring the formula for \(\lambda\)
and using \(\lambda^2=z\) gives
\[
 D(z)=z^4+18az^2+108bz-27a^2=0.
\]
This accounts for all four roots, one for each pair \(P,-P\).
Those abscissae are distinct over the algebraic closure. In particular,
the quotient \(A=\mathbf F_p[z]/(D)\) tests a polynomial identity on
all four lines, even if \(D\) factors over the prime field.

Write \(P_i=\pi^iP=(x_i,y_i)\), \(\lambda_i=\lambda(P_i)\).
In \(A\) compute
\[
 H=z^{(p-1)/2},\qquad w=zH^2,\qquad v=w(w(z)).
\]
We have \(\lambda_1=\lambda H\), \(w=3x_1=z^p\) and
\(v=3x_2=z^{p^2}\). The last step substitutes \(w\) into its own
degree-at-most-three representative since Frobenius fixes the
coefficients. The same power \(H\) determines both the abscissa and
the slope relation. No polynomial inversion or square root is needed.

## The sign and the exceptional lines

When \(t\ne0\), use the integer sign \(\epsilon=\pm1\) representing
\(pt\bmod3\). The characteristic equation gives
\(P_2=t(P_1-\epsilon P)\), so the abscissa of \(P_2\) is the one for
\(P_1-\epsilon P\). On lines where \(x_1\ne x\), the secant formula gives
\[
 (x_1-x)^2(x_2+x_1+x)-f(x_1)-f(x)=2\epsilon y_1y.
\]
Multiply the left side by 27 and expand it to obtain
\[
 U=(w-z)^2 v-(w+z)(zw+9a)-54b .
\]
Using \(\lambda\lambda_1=zH\), the sign test becomes
\[
 \boxed{\quad 2zHU=\epsilon\,3(z^2+3a)(w^2+3a)\quad}. \tag{1}
\]

If \(x_1=x\), then \(P_1=\beta P\) with \(\beta=\pm1\).
A nonzero trace here forces both eigenvalues to be \(\beta\), since
opposite eigenvalues would sum to zero. Thus \(p\equiv1\bmod3\) and
\(\epsilon=-\beta\). The secant's expanded left side becomes
\(-2f(x)\), exactly \(2\epsilon y_1 y\). Equation (1) therefore holds
even on fixed lines and for the scalar actions \(I\) and \(-I\).
If \(z=0\), the division polynomial gives \(a=0\), and (1) reduces
to \(0=0\) on that line. At every nonzero \(z\) the right-hand factor
is nonzero, since both \(2y\lambda\) and \(2y_1\lambda_1\) are nonzero.
Thus the four-line comparison distinguishes the two signs.

For \(t=0\) the characteristic equation gives \(\pi^2=-pI\).
Frobenius itself cannot be scalar because its determinant is nonzero
and a nonzero scalar in dimension two has nonzero trace modulo three.
Conversely, if \(\pi^2\) is scalar but \(\pi\) is not, then \(t=0\).
An invertible linear map fixes every line exactly when it is scalar.
We can therefore recognize zero trace by \(v=z\) and \(w\ne z\) in \(A\).

In this case neither sign can satisfy (1) throughout \(A\).
A nonscalar map has at most two fixed lines. Choose a nonfixed line
with \(z\ne0\), possible since at most one of the four has \(z=0\).
All the preceding products are reversible there. Either sign match
would give \(x(P_1-\epsilon P)=x(P_2)=x(P)\), making \(P_1\)
a multiple of \(P\), a contradiction. The implementation checks that
exactly one of the two sign tests and the zero-trace test succeeds.

| Test | \(t\bmod 3\) | \(N\) for \(p\equiv1\) | \(N\) for \(p\equiv2\) |
| --- | --- | ---: | ---: |
| Positive sign | \(p\) | 1 | 1 |
| Negative sign | \(-p\) | 0 | 2 |
| Zero trace | 0 | 2 | 0 |

## Arithmetic and cost

For \(z^4=c_0+c_1z+c_2z^2\), multiplying two cubic representatives
gives coefficients \(h_0,\ldots,h_6\). Replace \(h_4\) by
\(h_4+c_2h_6\) and fold degrees four, five and six into the low
coefficients. Every individual field product is canonical. The
post-reduction sums for degrees zero through three are bounded by
\(2p,4p,6p,6p\) respectively, with strict inequalities. Multiplying
by \(z\) uses only the dropped cubic coefficient and three products.
After that shift the bounds are \(p,3p,5p,6p\). Thus both choices
in the exponent loop remain below \(6p\), and all sums fit in their
64-bit limbs. Products of two loose inputs are below \(36p^2<Rp\)
for both radix \(R=2^{52}\) and \(2^{64}\). This is the same
Montgomery reduction condition used by the center ladder.

A square uses ten coefficient products and nine reduction products.
A general polynomial product takes sixteen plus nine. Each exponent
bit uses one square and one shift, with the choice masked per lane.
For maximum bit width \(b_p\), the source-level field-product count
is \(22(b_p-1)+157\), or 927 at 36 bits. This counts each vector
operation once across the batch. It excludes adds, masks, normalization,
checks and the surrounding Hasse search. A step of twelve decreases the
variable search dimensions, but its total benefit depends on prime
size, register pressure and the implementation used for comparison.
