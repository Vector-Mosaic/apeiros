"""Staging controls for the 320-bit Cartesian Fourier experiment."""

from dataclasses import replace
from fractions import Fraction as F
import os
from pathlib import Path
import struct
import unittest
from unittest.mock import patch

if __package__:
    from . import chart_fourier as cf
else:
    import chart_fourier as cf


def exact(raw):
    digits = [int.from_bytes(raw[j:j+64],"little",signed=True) for j in range(0,len(raw),64)]
    return tuple(F(v,digits[-1]) for v in digits[:-1])


class Proof(unittest.TestCase):
    def test_model_margin(self):
        coefficient,model = cf.bound()
        self.assertLess(coefficient,F("2.67e-55"))
        self.assertLess(model,F("1.901762e-39"))
        self.assertGreater(model,F("1.9e-39"))
        with patch.object(cf.form,"MODEL_ERROR","1e-39"):
            with self.assertRaisesRegex(ArithmeticError,"budget"):
                cf.bound()

    def test_translation_and_exact_coordinates(self):
        # The unreduced horizontal coordinate can be much larger than
        # a 320-bit significand. Compare both exact transport and sheet.
        for m in cf.geo.DIVISORS:
            h = cf.geo.L//m
            for k in (0,h//2,h-1):
                for center in ((F(-2,7),F(13,19)),(F(h//2-k,m),F(h,m))):
                    with self.subTest(m=m,k=k,center=center):
                        key,raw = cf.locate(m,k,center,cf.origin(center))
                        translated = (center[0]+F(h,m)*10**120,center[1])
                        self.assertEqual((key,raw),cf.locate(m,k,translated,cf.origin(translated)))
                        (a,_,c,d),x,y = cf.form._reduce(m,k,center)
                        cx,cy = cf.form._chart_center(x,y)
                        u,w = c*(m*center[0]+k)+d*h,c*m*center[1]
                        norm = u*u+w*w
                        scale = cf.geo.L*center[1]/cy/norm**2
                        self.assertEqual(exact(raw),((x-cx)/cy,(y-cy)/cy,
                            (u*u-w*w)*scale,-2*u*w*scale,u*w/norm,-w*w/norm))
                        (p,q,t,s,width),_,cols,last,offset = key
                        self.assertEqual(p*s-q*t,1)
                        self.assertEqual((a*t+c*(s+t*(offset//cols)))%90,0)
                        self.assertLess(last,96*width)
                        self.assertGreaterEqual(last*cy,60*width)
                        self.assertEqual(F(2*(offset%cols)+1-cols,2*cols),cx)

    def test_every_row_is_compared_before_cancellation(self):
        # Equal-and-opposite changes have an unchanged total. Reject the
        # bad row anyway. A one-unit change inside the bound is legitimate.
        reference = bytearray(cf.STRIDE*2),[cf.MODEL]*2
        candidate = bytearray(cf.STRIDE*2),[cf.MODEL]*2
        candidate[0][0] = 1
        candidate[0][24] = 1
        check = cf.compare_rows(reference,candidate,2)
        self.assertEqual(check["changed_components"],2)
        n = int(check["max_l1_distance_q192"])
        self.assertLess((n-1)**2,2<<96)
        self.assertGreaterEqual(n**2,2<<96)
        for j,v in enumerate((1<<80,-(1<<80))):
            start = cf.STRIDE*j
            candidate[0][start:start+24] = v.to_bytes(24,"little",signed=True)
        with self.assertRaisesRegex(ArithmeticError,"wire 0"):
            cf.compare_rows(reference,candidate,2)
        for invalid in ((reference[0][:-1],reference[1]),(reference[0],[cf.MODEL-1]*2)):
            with self.assertRaisesRegex(ArithmeticError,"incomplete"):
                cf.compare_rows(reference,invalid,2)


class Native(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = cf.Native(Path(os.environ["CHART_FOURIER_LIBRARY"]))
        # Choose a point whose transform at one HNF is the exact center
        # of a width-one chart. Its transport is the identity.
        _,m,k = cf.geo.orbit()[7]
        h = cf.geo.L//m
        cls.center = ((h*cf.form.X0-k)/m,h*cf.form.Y0/m)
        cls.data = cf.layout(cls.center,[7])

    def test_identity_cusp(self):
        self.assertEqual(exact(self.data.rows[4:]),(0,0,1,0,0,0))
        self.assertEqual(self.data.stats()["eta_points"],96)
        actual,_ = self.native.generate(self.data)
        payload,report = cf.q.jet_part([7],self.center)
        cf.compare_rows((payload,list(map(int,report["errors"]))),actual,1)
        # The constant term has a directly evaluated reference.
        _,m,k = cf.geo.orbit()[7]
        with cf.ctx.workprec(384):
            y = cf.form._real(self.center[1])
            z = cf.acb(cf.form._real(self.center[0]),y)
            h = cf.geo.L//m
            expected = y*m/h * cf.form._newform((m*z+k)/h)
            first = cf.geo.decode(actual[0])
            value = cf.acb(first[0],first[1])/cf.Q
            self.assertGreater(abs(value),cf.arb("1e-9"))
            self.assertLess(abs(expected-value),cf.arb(actual[1][0])/cf.U)

    def test_full_transport_and_periodic_shifts(self):
        center = F(-2,7),F(13,19)
        ids = range(16)
        data = cf.layout(center,ids)
        self.assertGreater(len(data.sheets),1)
        self.assertTrue(any(pos>=data.bands[j][2] for j,pos in data.charts))
        actual,_ = self.native.generate(data)
        payload,report = cf.q.jet_part(ids,center)
        baseline = payload,list(map(int,report["errors"]))
        cf.compare_rows(baseline,actual,len(ids))
        cf.independent_checks(center,[0,3,7,15],(baseline,actual))
        actual[0][10] ^= 1
        with self.assertRaisesRegex(ArithmeticError,"projection mismatch"):
            cf.independent_checks(center,[0],(actual,))

    def test_bad_sheet_period_band_and_transport(self):
        data = self.data
        for invalid in (
            replace(data,sheets=[(1,0,0,1,2)]),
            replace(data,bands=[(*data.bands[0][:3],1)]),
            replace(data,charts=[(0,5)]),
            replace(data,rows=data.rows[:-1]),
            replace(data,rows=bytearray(struct.pack("<I",1))+data.rows[4:]),
            replace(data,rows=data.rows[:4]+bytearray(7*64)),
        ):
            with self.assertRaises(ArithmeticError):
                self.native.generate(invalid)


if __name__=="__main__":
    unittest.main()
