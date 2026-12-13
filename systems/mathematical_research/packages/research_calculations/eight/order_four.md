# Group order modulo four from one cubic and one quadratic character

[order_four.hpp](order_four.hpp) returns an ordinary integer in
\(\{0,1,2,3\}\) in each scalar or SIMD lane of the [Hasse search](hasse.md).
The residue belongs to the **probe twist** \(y^2=f(x)=x^3+Ax+B\).
A nonsquare twist negates the trace, so its order and the original
order sum to \(2(p+1)\). They are negatives modulo four. Using the
residue for the wrong twist can therefore exclude the true order.

The caller supplies good primes \(3<p<2^{36}\), initialized Montgomery
arithmetic, a finite probe \((q_x,q_y)\) on each twist and a common
width from 3 to 36 bits covering all the primes. The code checks the
width, oddness, lower bound, affine denominator and nonzero cubic
discriminant. It relies on the caller for primality and probe binding.

## Counting without enumerating field elements

Write \(z\) for the number of rational roots and \(k\) for the number
of inputs with a nonsquare value. Including infinity gives
\[
 N=1+z+2(p-z-k)=2p+1-z-2k,\qquad
 P=\prod_{x\in\mathbb F_p,\ f(x)\ne0} f(x),\qquad \chi(P)=(-1)^k.
\]
Here \(\chi(u)=u^{(p-1)/2}\) for \(u\ne0\). Its square is one by
Fermat's theorem. The \((p-1)/2\) distinct nonzero squares all have
character one, exhausting the roots of \(t^{(p-1)/2}-1\).
Since \(2p+1\equiv3\bmod 4\), only z and the sign of this product
matter. A separable cubic has zero, one or three rational roots.

## Classifying the roots

In the quotient by f, put
\[
 x^3=Cx+D,\quad C=-A,\quad D=-B=q_x(q_x^2+A)-q_y^2,
\]
\[
 g=x^p=a+bx+cx^2,\qquad H=x-g=\alpha+\beta x+\gamma x^2.
\]
Frobenius permutes the three distinct roots in a splitting field.
It fixes exactly the elements of the base field since those exhaust
the roots of \(t^p-t\). The polynomial g acts as this permutation on
the roots. Two reduced representatives agreeing on all three roots
are equal, since their difference has degree at most two.

The roots have sum zero and sum of squares \(2C\). The sum of H
over the roots is zero, hence \(3\alpha+2C\gamma=0\). The code checks
this as \(\alpha+2U=0\) with \(U=\alpha+C\gamma\). The quadratic
coefficient of \(g(g(x))\) is \(ch\), where
\[
 h=b(b+1)+c(2a+Cc)=L-3\beta+2,\qquad L=\beta^2-\gamma U.
\]
Indeed the difference between the two expressions for h is
\(\gamma(3\alpha+2C\gamma)\). Reusing L saves products.

For \(c\ne0\) the permutation cannot be the identity. A transposition
has \(g(g(x))=x\), so \(h=0\). A three-cycle has
\(g(g(x))+g(x)+x=0\) by the sum of all three roots, so \(h=-1\).
For \(c=0\) the sum identity gives \(a=0\). Then \(g=bx\), with
\(b=1\) for the identity, \(b=-1\) for a transposition and
\(b^2+b+1=0\) for a three-cycle. Thus \(h=2,0,-1\) respectively in
all cases. These classes are distinct for the allowed primes.

## One character argument per lane

Multiplication by H in the basis \(1,x,x^2\) has matrix
\[
 \begin{pmatrix}
 \alpha & W & D\beta\\
 \beta & U & T\\
 \gamma & \beta & U
 \end{pmatrix},\qquad W=D\gamma,\quad T=C\beta+W.
\]
Its first-row cofactors are \(Q=U^2-\beta T\),
\(-M=-(\alpha\beta-\gamma W)\) and L. The determinant is
\(\alpha Q-WM+D\beta L\). Evaluating at the three roots gives an
invertible change of basis over the splitting field, in which
multiplication by H is diagonal with entries \(H(r)=r-r^p\).

**No rational roots.** For every root r,
\(\prod_{x\in\mathbb F_p}(x-r)=r-r^p\) by factoring \(t^p-t\) and
using odd p. Multiplying over the three roots gives exactly P, the
nonzero determinant above.

**One rational root r.** Write s and t for the other two roots,
interchanged by Frobenius. The product of \(x-r\) over \(x\ne r\)
is \(-1\) by pairing inverses. The two remaining factors contribute
\((s-t)(t-s)/((r-s)(r-t))\), so
\[
 P=\frac{(s-t)^2}{f'(r)},\qquad \chi(P)=-\chi(f'(r)).
\]
The minus sign follows from \((s-t)^p=t-s\).
To recover the derivative's character without division, use
\[
 \gamma^2 f(x)-(\gamma x-\beta)H(x)=Lx+M.
\]
Both f and H vanish at r. If \(\gamma\ne0\) and \(L=0\), then
\(M=0\) and the quadratic H divides f. This would give two common
roots, impossible since H vanishes only at the rational root among
the three. If \(\gamma=0\), then \(\beta\ne0\) because H vanishes at
exactly one root, and \(L=\beta^2\ne0\). Thus
\(3M^2+AL^2=L^2 f'(r)\) is nonzero and has the required character.

**Three rational roots.** The three points with zero ordinate and
infinity form the full rational subgroup of points killed by two.
Its cosets have size four, so \(4\mid N\). This alone does not
establish a point of order four. Use one as a safe argument in
these lanes.

The code blends the arguments before a single vector exponentiation
and checks the result is one of the two signs. Substitution into the
count for N gives the complete residue rule.

| h | z | Argument | N mod 4 if positive | N mod 4 if negative |
| ---: | ---: | --- | ---: | ---: |
| −1 | 0 | Determinant | 3 | 1 |
| 0 | 1 | \(3M^2+AL^2\) | 0 | 2 |
| 2 | 3 | 1 | 0 | Impossible |

## Exponentiation and field bounds

The two leading bits select \(1,x,x^2,Cx+D\) independently per lane,
including zero prefixes. For each remaining bit, write \(X=a+Cc\)
and \(Y=Dc\). Squaring and substituting for \(x^3,x^4\) gives
\[
 (u,v,w)=(a^2+2bY,\ 2bX+cY,\ b^2+c(a+X)).
\]
Select this triple for a zero bit or \((Dw,u+Cw,v)\) for a one bit.

The initial coefficients are canonical. Products return values
below p and every update gives \(a,c<2p,\ b<3p\), so \(X<3p,\ Y<p\),
\(2b<6p,\ a+X<5p\). All factors fit below \(6p\) and their products
below \(36p^2<Rp\) for both Montgomery radices \(R=2^{52},2^{64}\).
Multiplication by the Montgomery encodings of \(1,-1\) reduces
the loose coefficients when forming H. All subsequent field
arithmetic uses canonical residues.

For a width of n bits, the cubic loop takes \(10(n-2)\) products
including squares. The Legendre exponent takes \(2(n-1)\). Recovering
D, forming H, computing the two arguments and checking the
discriminant take another \(3+3+16+3\). This gives \(12n+3\) field
products, or 435 at 36 bits. Filtering to one residue in four halves
the leading table size in a balanced baby-step giant-step search
over the full interval. Table rounding, exceptional probes and the
serial exponent bits affect the elapsed benefit.
