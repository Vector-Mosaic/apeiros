"""Staging IFMA transport controls, including a rational monomial expansion."""

from __future__ import annotations

import ctypes as ct
from fractions import Fraction as F
from functools import cache
from math import comb
import os
from pathlib import Path
from random import Random
import struct
import unittest

if __package__:
    from . import chart_fixed as trial
else:
    import chart_fixed as trial

cf = trial.cf
Q = 1<<180
B = 1<<52
MASK = B-1
SIZE = cf.STRIDE+cf.geo.WIDTH
ZERO = (0,0)
IDENTITY = (0,0,1,0,0,0,1)
GEOMETRY = (
    IDENTITY,
    (1,1,10,0,0,0,9),
    (-1,1,-10,0,0,-9,9),
    (0,0,3,-4,2,-1,5),
    (5,5,30,-40,18,-9,45),
    (2,-2,0,-16,9,-9,18),
)


def encode(value):
    return struct.pack("<QQQq",value&MASK,(value>>52)&MASK,(value>>104)&MASK,value>>156)


def table(charts):
    return bytearray(b"".join(encode(x) for chart in charts for entry in chart for x in entry))


def coordinates(items):
    return bytearray(b"".join(struct.pack("<I",index)+b"".join(
        x.to_bytes(64,"little",signed=True) for x in point) for index,point in items))


def plus(a,b):
    return a[0]+b[0],a[1]+b[1]


def scale(z,n):
    return z[0]*n,z[1]*n


def multiply(a,b):
    return a[0]*b[0]-a[1]*b[1],a[0]*b[1]+a[1]*b[0]


def powers(x,n):
    entries = [(1,0)]
    for _ in range(n):
        entries.append(multiply(entries[-1],x))
    return entries


@cache
def exact(chart,point):
    """Use binomial coefficients and one common integer denominator per degree."""
    h = point[-1]
    beta = powers(point[:2],179)
    lam = powers(point[2:4],106)
    neg_mu = powers(scale(point[4:6],-1),105)
    hpow = [h**j for j in range(286)]
    weighted = [scale(z,hpow[179-j]) for j,z in enumerate(chart)]
    shifted = []
    answer = []
    for j in range(106):
        total = ZERO
        for n in range(j,180):
            addend = scale(multiply(weighted[n],beta[n-j]),comb(n,j))
            total = plus(total,addend)
        shifted.append(scale(multiply(total,lam[j+1]),hpow[j]))
        total = ZERO
        for k,coef in enumerate(shifted):
            total = plus(total,scale(multiply(coef,neg_mu[j-k]),comb(j+1,k+1)))
        answer.append((total,Q*hpow[180+j]<<(2*j)))
    return answer


def retained(x,y):
    # Exact signed product, then subtract the nonnegative low pieces the
    # fast path discards. The scalar check has no machine word overflow.
    x0,x1,x2 = x&MASK,(x>>52)&MASK,(x>>104)&MASK
    y0,y1,y2 = y&MASK,(y>>52)&MASK,(y>>104)&MASK
    discard = x0*y0 + B*(x0*y1+x1*y0) + B**2*((x0*y2&MASK)+(x1*y1&MASK)+(x2*y0&MASK))
    return x*y-discard


def dot(x,y):
    return (retained(x[0],y[0])+retained(x[1],-y[1]),
            retained(x[0],y[1])+retained(x[1],y[0]))


def down(z):
    return z[0]//Q,z[1]//Q


def emulate(chart,point):
    """Check the IFMA cut, carries, signed floors and radius bit for bit."""
    h = point[-1]
    beta = tuple(x*Q//h for x in point[:2])
    gamma = tuple(x*Q//(2*h) for x in point[2:4])
    d = tuple(-x*Q//(4*h) for x in point[4:6])
    lam = tuple(x*Q//h for x in point[2:4])
    buf = [ZERO]*106
    for value in reversed(chart):
        raw = [scale(value,Q)] + [scale(x,Q//2) for x in buf[:-1]]
        buf = [down(plus(a,dot(b,beta))) for a,b in zip(raw,buf)]
    for j in range(104,-1,-1):
        tail = ZERO
        for k in range(j+1,106):
            tail = down(plus(dot(buf[k],gamma),dot(tail,d)))
            buf[k] = tail
    for _ in range(2):
        for k in range(1,106):
            buf[k] = down(plus(scale(buf[k],Q),dot(buf[k-1],d)))
    digits = []
    radius = 1<<46
    for term in buf:
        for x in down(dot(term,lam)):
            digit = (x+(1<<35))>>36
            radius += abs(x-(digit<<36))<<12
            digits.append(digit)
    return digits,radius


class Transport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = trial.Fixed(Path(os.environ["CHART_FIXED_LIBRARY"]))
        rng = Random(611)
        limit = (1<<198)-1
        cls.charts = (
            tuple((1<<(35+2*j),-(1<<(35+2*j))) if j<80 else ZERO for j in range(180)),
            tuple((limit,(-1)**j*limit) for j in range(180)),
            tuple((rng.randint(-limit,limit),rng.randint(-limit,limit)) for _ in range(180)),
            tuple(((-1)**j*((1<<(j+18))-1),-limit) for j in range(180)),
        )
        cls.source = table(cls.charts)
        cls.fn = cls.engine.lib.fixed_polynomials
        cls.fn.argtypes = [ct.c_void_p,ct.c_size_t]*3
        cls.fn.restype = ct.c_int

    def invoke(self,records,source=None):
        raw = self.source if source is None else source
        rows = coordinates(records)
        out = bytearray(len(records)*SIZE)
        code = self.fn(cf.buffer(raw),len(raw),cf.buffer(rows),len(rows),cf.buffer(out),len(out))
        if code:
            raise ArithmeticError(f"fixed transport rejected fixture {code}")
        return [(cf.geo.decode(out[i:i+cf.STRIDE]),
                 int.from_bytes(out[i+cf.STRIDE:i+SIZE],"little")) for i in range(0,len(out),SIZE)]

    def test_range_and_error(self):
        magnitude,error = trial.proof()
        self.assertLess(magnitude,1<<27)
        self.assertLess(error,F(1,1<<146))

    def test_horizontal_conversion_and_wire_order(self):
        # Real bands in a permuted wire order, repeating the first row
        # in a partial final vector. Exercise the actual DFT output path.
        ids = [15,1,4,8,14,9,5,11,2,6,3,0,13,10,12,7,15]
        data = cf.layout((F(-2,7),F(13,19)),ids)
        self.assertGreater(len(data.bands),1)
        self.assertLess(len(data.charts),len(ids))
        baseline = cf.Native(Path(os.environ["CHART_FIXED_LIBRARY"]))
        control,_ = baseline.generate(data)
        fixed,_ = self.engine.generate(data)
        trial.transport_check(control,fixed,len(ids))
        self.assertEqual(fixed[0][:cf.STRIDE],fixed[0][-cf.STRIDE:])
        self.assertEqual(fixed[1][0],fixed[1][-1])

    def test_horizontal_rejects_oversized_coefficient(self):
        # Synthetic eta quotient, confined to this call. At the zero
        # cusp its denominator contains eta(360i)^2, giving large finite
        # coefficients. Reject in conversion before the transport runs.
        engine = trial.Fixed(Path(os.environ["CHART_FIXED_LIBRARY"]))
        engine.eta[:] = [1,90]*6 + ([0]*6+[1,1])*4
        data = cf.Layout([(0,-1,1,0,90)],[(0,30,1,8)],[(0,0)],coordinates([(0,IDENTITY)]))
        with self.assertRaisesRegex(ArithmeticError,r"enclosure \(5\)"):
            engine.generate(data)

    def test_all_lanes_and_partial_groups(self):
        for n in range(4,17):
            records = [(i%4,GEOMETRY[i%6]) for i in range(n)]
            result = self.invoke(records)
            self.assertEqual(len(result),n)
            for i,((chart,point),(digits,radius)) in enumerate(zip(records,result,strict=True)):
                with self.subTest(lane=i,n=n):
                    charged = 0
                    for j,((x,y),den) in enumerate(exact(self.charts[chart],point)):
                        for k,u in enumerate((x,y)):
                            num = abs(u*cf.Q-digits[2*j+k]*den)
                            charged += (num*(cf.U//cf.Q)+den-1)//den
                    self.assertLessEqual(charged,radius)
                    self.assertLessEqual(radius,(106<<48)+(1<<46))
            self.assertEqual(result[0][0][:160],[1,0]*80)
            self.assertEqual(result[0][1],(80<<48)+(1<<46))

    def test_discarded_digits_and_signed_carries(self):
        records = [(2,GEOMETRY[4]),(1,GEOMETRY[2]),(3,GEOMETRY[3])]
        # The synthetic native entry requires at least as many rows as charts.
        records.append((0,IDENTITY))
        expected = [emulate(self.charts[j],p) for j,p in records]
        self.assertEqual(self.invoke(records),expected)

    def test_malformed_and_boundary_inputs(self):
        valid = [(0,IDENTITY)]*4
        for v in (1<<198,-(1<<198)):
            with self.assertRaisesRegex(ArithmeticError,"fixture 2"):
                self.invoke(valid,bytearray(encode(v))+self.source[32:])
        corrupted = self.source[:]
        corrupted[6] |= 16
        with self.assertRaisesRegex(ArithmeticError,"fixture 2"):
            self.invoke(valid,corrupted)
        for invalid in ((0,0,1,0,0,0,0),(2,1,10,0,0,0,9),
                        (0,0,1,0,1,0,1),(0,0,2,0,0,0,1)):
            with self.assertRaisesRegex(ArithmeticError,"fixture 6"):
                self.invoke([*valid,(1,invalid)])
        with self.assertRaisesRegex(ArithmeticError,"fixture 6"):
            self.invoke([*valid,(4,IDENTITY)])

    def test_transport_only_detects_under_model_corruption(self):
        row = bytearray(cf.STRIDE),[cf.MODEL+(1<<46)]
        changed = row[0][:],row[1]
        changed[0][0] = 1
        self.assertEqual(cf.compare_rows(row,changed,1)["changed_rows"],1)
        with self.assertRaisesRegex(ArithmeticError,"transport-only"):
            trial.transport_check(row,changed,1)


if __name__=="__main__":
    unittest.main()
