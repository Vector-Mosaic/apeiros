# Exact point generation for the eight-curve search

[hasse.hpp](hasse.hpp) searches the entire Hasse interval with the
[probe and twist convention](README.md). These formulas accelerate
point generation for the paired table. They preserve the probe, sign,
candidate interval, ordering and ambiguity rules. The scalar and IFMA
paths use the same point identities. The complete Jacobian recurrence
also remains available for short and exceptional tables.

## First giant anchor

Work on a nonsingular short twist \(y^2=f(x)=x^3+Ax+B\) at an odd
good prime \(p>3\). The probe \(Q=(c,d)\) is affine with \(d\ne0\).
Recover \(B=d^2-c(c^2+A)\). The first giant row is centered on
\([n]Q\), where
\[
 h=\lfloor\sqrt{4p}\rfloor,\quad
 n=p+1-h+m+16(2m+1).
\]
Here \(m=\lfloor\sqrt{\max h}\rfloor+1\) across the participating
lanes. The paired path needs \(m\ge49\). Since \(p<2^{36}\), \(m\le725\)
and the displacement \(1+33m+16\) is smaller than the largest prime
in a paired batch. One extra bit beyond the largest prime width suffices.

For consecutive multiples \(P,R\), let \(s,t\) be their finite
abscissae. Their difference has abscissa c. Adding the two chord
formulas cancels the mixed ordinate term, giving
\[
 x(P+R)+c
 =\frac{2(f(s)+f(t))}{(s-t)^2}-2(s+t)
 =\frac{2((st+A)(s+t)+2B)}{(s-t)^2}.
\]
The tangent gives \(x(2P)=((3s^2+A)^2-8sf(s))/(4f(s))\).
Thus with abscissae \((X:Z),(U:V)\) the sum and double are
\[
\begin{aligned}
 D&=(XV-UZ)^2,\\
 (X_+:Z_+)&=\left(2(XU+AZV)(XV+UZ)+4B(ZV)^2-cD:D\right),\\
 (X_2:Z_2)&=\left((X^2-AZ^2)^2-8BXZ^3:
          4\left(XZ(X^2+AZ^2)+BZ^4\right)\right).
\end{aligned}
\]
These formulas allow \(c=0\). For equal finite abscissae the
consecutive points are opposites because Q is nonzero. The sum numerator
then scales as \(4f(s)\), nonzero because \(2P=\pm Q\ne O\).
At a finite root of f the doubling numerator scales as \(f'(s)^2\ne0\).
When either point is infinity, substitution gives the correct sum
with abscissa c. The doubling of infinity remains infinity.

Begin with \(O,Q\). For a binary prefix k, keep the abscissae of
\([k]Q,[k+1]Q\). At each bit the sum is the odd multiple and the
selected double is the even one. Exchange the two entries on bit
transitions to put the point to double first. Undo the final exchange
when n is odd. Leading zero bits preserve the initial pair.

## Recovering the sign

Take \(P=[n]Q\), \(s=X/Z=x(P)\), and \(t=U/V=x(P+Q)\). The short
twist chord formula gives
\[
 2d\,y(P)=f(s)+d^2-(s+c+t)(s-c)^2
         =(sc+A)(s+c)+2B-t(s-c)^2 .
\]
This identity also holds at \(P=Q\). Define
\[
 J=2dZV,\quad L=2dVJ,\quad
 H=((Xc+AZ)(X+cZ)+2BZ^2)V-U(X-cZ)^2.
\]
The Jacobian triple \((XL,HL,J)\) recovers \(s,y(P)\) upon division
by \(J^2,J^3\). If \(V=0\), then \(P=-Q\) and the implementation
returns it directly. If \(Z=0\), the zero denominator forces the
complete fallback.

## Field bounds

The ladder uses canonical Montgomery products, with unsimplified
linear combinations between multiplications. The sum numerator is
below \(7p\), the double numerator below \(9p\) and its denominator
below \(8p\). The sum denominator is canonical. All subtractions
include enough multiples of p to stay nonnegative. Thus every factor
is below \(9p\) and \(xy<81p^2<Rp\) for \(R=2^{52}\) or \(2^{64}\).
This bound concerns this search at \(p<2^{36}\). It lets the scalar
reduction finish with one subtraction, and both high limbs in the
IFMA reduction stay below p. Multiply by the encoded one to
canonicalize each final word before recovering coordinates.

## Chains and simultaneous inverses

For repeated addition of a fixed step, first rescale the two inputs
to a common Jacobian denominator Z, the product of their denominators.
Write \(h=X_2-X_1,\ t=Y_2-Y_1,\ u=h^2X_1,\ v=h^2X_2\) and
\(w=Y_2(v-u)\). The sum is \((x,t(v-x)-w,hZ)\) with \(x=t^2-u-v\).
Since \(v-u=h^3\), the step at the new denominator is \((v,w,hZ)\).
This costs seven field products including squares. Begin the sequence
of positive multiples with a separate doubling. The same recurrence
supports the contiguous [conductor-90 seeds](../cofactor/wide.md#projective-seeds)
and the eight-curve row centers separated by 33 slots.

Divide seed and slope denominators among 16 columns. Save each slot's
prefix product within the column. Pair the final column products in
a balanced tree. Invert the root by raising to \(p-2\), accumulating
low bits first to let the next square run alongside the current
product. For a node \(xy\), multiplying its reciprocal by y gives
\(1/x\), and vice versa. Recover the column inverses down the tree.
Walk each column backwards using its saved prefixes to recover each
factor's reciprocal. Fewer serial dependencies are needed, while each
batch still requires one Fermat inversion per lane.

A vanishing denominator, including an equal-abscissa addition in a
chain, causes the complete Jacobian table to be rebuilt for that batch.
The complete path still checks every baby for infinity, a vanishing
ordinate or a repeated abscissa, and handles giants at infinity.

## One duplicate check for a finite table

A successful paired table contains only finite points. All offsets and
anchors passed the denominator check, and an infinite sum of two finite
points would require equal abscissae, excluded by the slope inversion.
Let \(d\) be the order of Q. Finiteness of \(Q,\ldots,[m]Q\) gives
\(d>m\). Two distinct babies with the same abscissa must be opposites,
so their indices sum to d. A zero ordinate at index i implies \(2i=d\).
The baby validity check therefore fails exactly when \(d\le2m\).

When \(d=2m\) the last ordinate is zero. When \(m<d<2m\), the last
abscissa repeats the one at \(d-m\), an earlier index. Check the final
ordinate and search its bucket starting at the entry preceding the
last insertion. This tests the entire prefix with one lookup. A bucket
tag alone never establishes a match. Every giant match still compares
full abscissae and both signs of the full ordinates. A valid baby table
can still yield ambiguous evidence. The witness limit and subsequent
probe intersections remain in effect.

## Staging controls

Follow [the staging procedure](../STAGING.md) for the native build and
[test_hasse.cpp](test_hasse.cpp). Its direct checks compare both
coordinates of each ladder result with the complete Jacobian multiply.
They include leading zeros, the maximum bit pattern, mixed primes, a
zero probe abscissa, separate cases with \(A=0\) and \(B=0\), and
supersingular examples with a known group order. The controls exercise
zero at each inverse-tree leaf, loose products and exceptional batches.
They also compare the live affine points and ordered candidate lists.
On \(y^2=x^3+x\) modulo 199, compare both matchers on all 199 finite
prefixes of an order-200 generator. The last good prefix has length 99.
The next has a zero endpoint ordinate, then every remaining prefix
has a repeated endpoint abscissa. A prefix including the first infinity
in its interior must leave the paired path.
Use the independent physical-curve and timed controls before drawing
conclusions about a research workload.
