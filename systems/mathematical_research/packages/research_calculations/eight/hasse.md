# Exact point generation for the eight-curve search

[hasse.hpp](hasse.hpp) uses the [probe and twist convention](README.md)
to search for a group order in the Hasse interval. The scalar and IFMA
paths use the same point identities.

## Eligible orders

Let \(h=\lfloor\sqrt{4p}\rfloor\) and \(H=\max h\) across the batch.
On a long table compute the group order of the probe twist [modulo
four](order_four.md), giving \(r_4\). Above 30 bits also compute
\(r_3\) [modulo three](order_three.md). Use spacing \(s=4\) with
\(r=r_4\), or \(s=12\) with \(r=(9r_4+4r_3)\bmod12\). The two
coefficients are respectively 1 and 0 modulo four, 0 and 1 modulo
three. The switch reflects the measured cost of the second classifier
relative to the reduction in table size. Only the batch maximum width
chooses the method. Each lane uses its own residues.

Write \(L=p+1-h\), \(b=L+((r-L)\bmod s)\) and \(m=\lfloor\sqrt{H/s}\rfloor+1\).
For \(0\le j\le\lfloor2H/(s(2m+1))\rfloor\) take centers
\(C_j=b+s(m+j(2m+1))\). Then \(C_j+si\) for \(-m\le i\le m\)
runs over consecutive, disjoint groups of eligible integers starting
at b. This covers every possible order through \(p+1+h\). Discard
padding by testing the recovered trace against h. With \(D=[s]Q\),
an integer in this group annihilates Q precisely when
\([C_j]Q=[-i]D\). The initial giant uses Q even if the center is
outside the multiples of s. Recover the input trace using the
original probe sign only after reconstructing the candidate order.

The reduced table requires \(m\ge49\). On a short or exceptional
table, redo the search with \(s=1\), \(b=L\), including the complete
Jacobian recurrence when the paired table cannot be used. No partial
candidate list survives a failed construction. Discard a degenerate
probe and intersect usable evidence as in the original search.

## First giant anchor

Work on a nonsingular short twist \(y^2=f(x)=x^3+Ax+B\) at an odd
good prime \(p>3\). The probe \(Q=(c,d)\) is affine with \(d\ne0\).
Recover \(B=d^2-c(c^2+A)\). The first giant row is centered on
\([n]Q\), where
\[
 n=C_0+16s(2m+1)=b+s(33m+16).
\]
Since \(p<2^{36}\), \(m\le725\). A paired batch has
\(\max p\ge (48^2s)^2/4\). The displacement from L is at most
\(s-1+s(33m+16)\), smaller than this lower bound for the largest
prime. One extra bit beyond the largest prime width suffices.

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

Let \(R=2^{52}\) for IFMA. When \(0\le x,y<R\) and \(xy<Rp\), put
\(q=xy\,p^{-1}\bmod R\) with \(0\le q<R\). The products \(xy\) and
\(qp\) have equal low limbs. Their high limbs are both below p, so
\[
 T(x,y)=p+\lfloor xy/R\rfloor-\lfloor qp/R\rfloor
       =p+(xy-qp)/R
\]
lies in \((0,2p)\) and represents \(xy/R\bmod p\). The high-limb
multiply-add incorporates the bias p. The zero residue returns p,
including when either input is zero. Use T where the next operation
accepts both representations. Ordinary field products still return
canonical residues. Scalar products remain canonical with \(R=2^{64}\).

Let \(M=2p\) for the vector ladder, \(M=p\) for the scalar ladder.
Each field product is below M. The ladder adds M before subtracting
such a product. The sum numerator is below \(7M\), its denominator
below M, the double numerator below \(9M\) and its denominator below
\(8M\). This bound is invariant under the exchanges. All factors
therefore lie below \(18p<R\) with \(xy<324p^2<Rp\) at \(p<2^{36}\).
Multiplication by encoded one canonicalizes each final word before
recovering coordinates or testing for infinity.

## Chains and simultaneous inverses

For repeated addition of a fixed step, first rescale the two inputs
to a common Jacobian denominator Z, the product of their denominators.
Write \(h=X_2-X_1,\ t=Y_2-Y_1,\ u=h^2X_1,\ v=h^2X_2\) and
\(w=Y_2(v-u)\). The sum is \((x,t(v-x)-w,hZ)\) with \(x=t^2-u-v\).
Since \(v-u=h^3\), the step at the new denominator is \((v,w,hZ)\).
This costs seven field products including squares. Begin the sequence
of positive multiples with a separate doubling. The same recurrence
supports both contiguous seeds and row centers separated by 33 slots.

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
chain, rejects the paired construction. Each seed denominator is
canonical and each affine difference \(x_A+p-x_D\) lies in \((0,2p)\).
Column products and inverses can use T. Test for both 0 and p at the
root before the first inversion. A zero anywhere reaches that test
because the factors lie in a field. Retry the full interval and use
the complete Jacobian table if necessary.
The complete path still checks every baby for infinity, a vanishing
ordinate or a repeated abscissa, and handles giants at infinity.

## Recovering only the ordinates used by the matcher

Keep the initial 16 babies and all row centers as canonical affine
points. For a center A and a positive offset D, the two slopes are
\(\lambda_\pm=(y_A\mp y_D)/(x_A-x_D)\). The vector table keeps each
slope in \((0,2p)\) and evaluates the abscissa as
\[
 T(\lambda_\pm,\lambda_\pm)+2p-x_A-x_D .
\]
This value lies in \([0,4p)\). Subtract \(2p\) and then p whenever
the corresponding difference is nonnegative. Only full canonical
abscissae enter the hash and equality checks.

The contiguous abscissa array reuses the inverse prefixes. Row j
stores prefixes at \(16j,\ldots,16j+15\) for \(j>0\). On the backwards
pass its output begins at \(16+33j\), beyond all prefixes still
required. The first 16 entries are free for the initial babies.
The offset points' ordinate slots hold slopes. Their other point
fields are unused. The scalar table retains both complete coordinates.

For a request in a single lane, return a seed's ordinate directly or
recover the offset ordinate as
\(T(\lambda_\pm,x_A+p-x_\pm)-y_A\bmod p\). Here T uses an exact
128-bit product and the same 52-bit Montgomery radix as the vector
table. This gives the canonical ordinate, including zero. Only the
final baby and actual abscissa matches require these lookups. Per
offset pair the vector arithmetic uses two slopes and two squares
in addition to the shared inversion work. It omits two vector
ordinate products and pays for each requested ordinate individually.

## One duplicate check for a finite table

A successful paired table contains only finite points. All offsets and
anchors passed the denominator check, and an infinite sum of two finite
points would require equal abscissae, excluded by the slope inversion.
Let \(d\) be the order of D. Finiteness of \(D,\ldots,[m]D\) gives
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

## Arithmetic controls

The direct checks in [test_hasse.cpp](test_hasse.cpp) compare both
coordinates of each ladder result with the complete Jacobian multiply.
They include leading zeros, the maximum bit pattern, mixed primes, a
zero probe abscissa, separate cases with \(A=0\) and \(B=0\), and
supersingular examples with a known group order. The controls exercise
both zero representations at each inverse-tree leaf and the root, loose
products and exceptional batches. They retrieve every live point through
the lookup used by the matcher, check the coordinate bounds, compare
both coordinates and compare ordered candidate lists.
Directly enumerate the points of every nonsingular short model over
the prime fields from 5 through 61. Check each residue against the
count. At large primes compare the two reduced tables with complete
Jacobian multiplication and their candidates with the unreduced
list filtered independently by the congruences.
On \(y^2=x^3+x\) modulo 199, compare both matchers on all 199 finite
prefixes of an order-200 generator. The last good prefix has length 99.
The next has a zero endpoint ordinate, then every remaining prefix
has a repeated endpoint abscissa. A prefix including the first infinity
in its interior must leave the paired path. Construct actual paired
rows with prefixes of lengths 99 through 101. Check both signs of the
match at baby 50, the zero ordinate and the repeated abscissa.
Use the independent physical-curve and timed controls before drawing
conclusions about a research workload.
