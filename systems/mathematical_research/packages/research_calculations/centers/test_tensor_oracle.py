"""Check the full GMP control against literal signed physical rows on staging."""

import ctypes as ct
import mmap
import os
from pathlib import Path
from random import Random
import tempfile
import unittest


ROWS = 8*8*12*84
SUPPORT = 4*6*10*82
COLUMNS = 212
STRIDE = 24*COLUMNS
MAXIMUM = (1 << 174)-1
WORD = (1 << 64)-1


def masks():
    def active(width, count):
        return (1,)*count+(0,)*(width-count)

    def negate(axis):
        return tuple(-v for v in axis)

    def alternating(axis):
        return tuple(-v if i%2 else v for i,v in enumerate(axis))

    a,b,c,d = (active(n,k) for n,k in ((8,4),(8,6),(12,10),(84,82)))
    base = a+b+c+d
    # Same supports with changed signs on each separate axis, the same
    # prefix with new final supports, a repeated selector out of order,
    # and shifted masks including the final position on all four axes.
    shifted = tuple(v for axis in (a,b,c,d) for v in alternating(axis[2:]+axis[:2]))
    return [base, negate(a)+b+c+d, a+b+c+alternating(d),
            a+negate(b)+c+d, shifted, a+b+negate(c)+d, base,
            a+b+c+negate(d), a+b+c+alternating(d[1:]+d[:1])]


def encode(values):
    return b"".join(v.to_bytes(24,"little",signed=True) for v in values)


class TensorOracle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        library = ct.CDLL(str(Path(os.environ["CHART_FIXED_LIBRARY"]).resolve(strict=True)))
        cls.native = library.c90_full_oracle
        cls.verify = library.c90_verify_oracle
        ptr,size = ct.c_void_p,ct.c_size_t
        for fn in (cls.native,cls.verify):
            fn.argtypes = [ptr,size,ptr,ptr,size,ptr,size,ptr,ptr]
            fn.restype = ct.c_int
        # Nonidentity permutation. The reference walks wire order and
        # inverts the permutation by arithmetic, without the native table.
        cls.inverse = (ct.c_uint16*ROWS)(*((127*i+431)%ROWS for i in range(ROWS)))
        cls.radii = (ct.c_uint64*ROWS)()
        cls.matrix = bytearray(ROWS*STRIDE)
        cls.wire = (ct.c_uint8*len(cls.matrix)).from_buffer(cls.matrix)
        rng = Random(391)
        cls.values = []
        for _ in range(41):
            v = [rng.randint(-MAXIMUM,MAXIMUM) for _ in range(COLUMNS)]
            # Force the largest sums across every packed-group boundary.
            for j in (0,52,105,158,210):
                v[j:j+2] = MAXIMUM,-MAXIMUM
            cls.values.append(v)
        packed = list(map(encode,cls.values))
        cls.family = [rng.randrange(len(packed)) for _ in range(ROWS)]
        for i,t in enumerate(cls.family):
            cls.matrix[i*STRIDE:(i+1)*STRIDE] = packed[t]
            cls.radii[i] = 0 if i%29==0 else WORD if i%31==0 else rng.getrandbits(64)

    @classmethod
    def tearDownClass(cls):
        # Release the 328 MB fixture when sharing the test process.
        del cls.wire,cls.matrix,cls.radii,cls.inverse,cls.family,cls.values

    def invoke(self,patterns,expected=0,*,verify=False,**override):
        count = len(patterns)
        signs = (ct.c_int8*(112*count))(*(v for mask in patterns for v in mask))
        out = None if verify and "output" in override else (ct.c_uint8*(count*STRIDE))()
        sums = (ct.c_uint64*(2*count))()
        args = dict(wire=self.wire, size=len(self.matrix), inverse=self.inverse,
                    signs=signs, count=count, output=out, length=count*STRIDE,
                    radii=self.radii, sums=sums)
        args.update(override)
        fn = self.verify if verify else self.native
        self.assertEqual(fn(*args.values()),expected)
        return (None if verify else bytes(out)),[sums[2*i]+(sums[2*i+1]<<64) for i in range(count)]

    def reject(self,patterns,status,**override):
        for verify in (False,True):
            self.invoke(patterns,status,verify=verify,**override)

    def verify_file(self,patterns,body,status):
        with tempfile.TemporaryFile() as file:
            file.write(body)
            file.flush()
            os.fsync(file.fileno())
            # A shared writable mapping exposes accidental replacement
            # of corrupt expected bytes, both in memory and on disk.
            with mmap.mmap(file.fileno(),0,access=mmap.ACCESS_WRITE) as view:
                address = ct.addressof(ct.c_uint8.from_buffer(view))
                _,sums = self.invoke(patterns,status,verify=True,output=address)
                self.assertEqual(view[:],body)
            file.seek(0)
            self.assertEqual(file.read(),body)
        return sums

    def literal(self,pattern):
        # Independent ordinary Python integers, no radix packing or
        # prefix reductions. Every selected physical row contributes.
        step = pow(127,-1,ROWS)
        total = [0]*COLUMNS
        error = used = 0
        for i in range(ROWS):
            t = ((i-431)*step)%ROWS
            t,d = divmod(t,84)
            t,c = divmod(t,12)
            a,b = divmod(t,8)
            weight = pattern[a]*pattern[8+b]*pattern[16+c]*pattern[28+d]
            if weight:
                row = self.values[self.family[i]]
                if weight>0:
                    total = [x+y for x,y in zip(total,row,strict=True)]
                else:
                    total = [x-y for x,y in zip(total,row,strict=True)]
                used += 1
                error += self.radii[i]
        self.assertEqual(used,SUPPORT)
        return total,error

    def test_every_component_and_uncancelled_radius(self):
        patterns = masks()
        output,sums = self.invoke(patterns)
        for p,pattern in enumerate(patterns):
            with self.subTest(pattern=p):
                signed,error = self.literal(pattern)
                self.assertEqual(output[p*STRIDE:(p+1)*STRIDE],encode(signed))
                self.assertGreater(error,WORD)
                self.assertEqual(sums[p],error)
        self.assertEqual(int.from_bytes(output[:24],"little",signed=True),SUPPORT*MAXIMUM)
        self.assertEqual(output[2*STRIDE:2*STRIDE+24],bytes(24))
        self.assertEqual(sums[2],sums[0])
        self.assertNotEqual(sums[4],sums[0])
        self.assertEqual(self.verify_file(patterns,output,0),sums)

    def test_verify_retains_corrupt_file_and_all_radii(self):
        patterns = masks()
        output,sums = self.invoke(patterns)
        # Last and first bytes across each internal GMP boundary,
        # across a repeated selector's row edge, and both file ends.
        cuts = [j*STRIDE+j*53*24 for j in (1,2,3)] + [6*STRIDE]
        for index in [0,len(output)-1]+[i for cut in cuts for i in (cut-1,cut)]:
            with self.subTest(index=index):
                damaged = bytearray(output)
                damaged[index] ^= 0x80 if index%24==23 else 1
                self.assertEqual(self.verify_file(patterns,damaged,6),sums)

    def test_verify_rejects_writable_alias(self):
        # Both a sum beginning inside the matrix and one crossing into
        # it from the preceding word would overwrite retained bytes.
        buf = (ct.c_uint8*(STRIDE+32))()
        start = ct.addressof(buf)+16
        for destination in (start-8,start,start+STRIDE-8):
            self.invoke([masks()[0]],1,verify=True,output=start,sums=destination)
            self.assertEqual(bytes(buf),bytes(len(buf)))

    def test_reject_invalid_layout_and_masks(self):
        base = masks()[0]
        for arg in (dict(size=len(self.matrix)-1),dict(count=0),dict(length=STRIDE-1),
                    dict(length=2*STRIDE),dict(radii=None),dict(sums=None),dict(output=None)):
            self.reject([base],1,**arg)
        for value in (self.inverse[0],ROWS):
            invalid = (ct.c_uint16*ROWS)(*self.inverse)
            invalid[-1] = value
            self.reject([base],2,inverse=invalid)
        for j in (0,8,16,28):
            for bad in (0,-2,2):
                self.reject([base,base[:j]+(bad,)+base[j+1:]],3)

    def test_reject_out_of_range_unselected_row(self):
        # This row is outside the selector's support on all four axes.
        # Validate both strict bounds and the last packed group.
        position = (self.inverse[ROWS-1]+1)*STRIDE-24
        saved = self.matrix[position:position+24]
        try:
            for invalid in (1<<174,-(1<<174)):
                self.matrix[position:position+24] = encode([invalid])
                self.reject([masks()[0]],4)
        finally:
            self.matrix[position:position+24] = saved


if __name__=="__main__":
    unittest.main()
