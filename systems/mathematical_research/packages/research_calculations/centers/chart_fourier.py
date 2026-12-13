"""Compare Cartesian Fourier charts with literal 320-bit level-90 jets on staging."""

from __future__ import annotations

import argparse
from collections import Counter
import ctypes as ct
from dataclasses import dataclass
from fractions import Fraction as F
import json
import math
import os
from pathlib import Path
import resource
import struct
import sys
import time

import flint
from flint import acb, arb, ctx

if __package__:
    from . import geometry as geo, sheet_orbits, jet_inputs as form, qualify as q
else:
    import geometry as geo
    import sheet_orbits
    import jet_inputs as form
    import qualify as q

STRIDE = geo.COLUMNS * geo.WIDTH
COORD = 4 + 7*64
U = 1 << geo.ERROR_BITS
Q = 1 << geo.Q
MODEL = math.ceil(F(form.MODEL_ERROR)*U)
TIMER = time.perf_counter


def bound():
    """Exact rational model check. See chart_fourier.md for the estimates."""
    r = form.COMPACT
    if (form.PRECISION != 320 or form.ORDER != 105 or form.LEVEL != 90
            or r.degree != 179 or r.image != F(528,1000) or r.transport != F(1,4)
            or r.outer != F(995,1000) or form.L != geo.L or geo.COLUMNS != 212
            or geo.WIDTH != 24 or geo.Q != 144 or geo.ERROR_BITS != 192):
        raise ArithmeticError("Cartesian comparison contract changed")
    form._check_bound(r)
    # 2*pi*(1-p) > 2.96. The smallest Y/W is 3897/360000.
    rate = F(296,100)
    minimum = F(3897,360000)
    maximum = math.ceil(60/minimum)
    if (rate >= 2*F(314,100)*(1-r.image) or 1 + 1/(rate*minimum) >= 33
            or 2*F(22,7)*F(272,100)*90**3 >= 12_500_000):
        raise ArithmeticError("invalid Fourier majorant")
    e = F(2718,1000)
    alias = e**(-150)
    fourier = 12_500_000 / rate * (
        (maximum+1+33)/e**177 + (33+96*90)*alias/(1-alias)**2)
    tail = 90**3/(1-r.outer) * (r.image/r.outer)**180/(1-r.image/r.outer)
    transport = F(10,9) * 106 / (1-r.transport)**2
    total = transport * (tail+180*fourier)
    if total >= F(form.MODEL_ERROR):
        raise ArithmeticError("Cartesian Fourier model budget exceeded")
    return fourier,total


def origin(center):
    x,y = form.validate_center(center)
    scale = math.lcm(x.denominator,y.denominator)
    return int(x*scale),int(y*scale),scale


def locate(m, k, center, point):
    """Exact translation group, column and rational transport at one HNF."""
    (a,b,c,d), x,y = form._reduce(m,k,center)
    sheet = form._representative(-c % 90, a % 90)
    if a*d-b*c!=1 or (a*sheet[2]+c*sheet[3])%90:
        raise ArithmeticError("invalid Cartesian sheet")
    root,width,translation = sheet_orbits.sheets()[sheet[2:]]
    if width != 90//math.gcd(90,root[2]**2):
        raise ArithmeticError("invalid translation period")
    # Check sigma (root T^translation)^-1 has lower left divisible by 90.
    if (sheet[2]*(root[2]*translation+root[3])-sheet[3]*root[2])%90:
        raise ArithmeticError("invalid sheet translation")
    cx,cy = form._chart_center(x,y)
    bottom = F(433,500)
    level = 0
    while 9*bottom < 8*cy:
        bottom *= F(5,4)
        level += 1
    cols = math.ceil(4/bottom)
    col = (cx+F(1,2))*cols - F(1,2)
    if (9*bottom != 8*cy or not 1<=cols<=5 or col.denominator!=1
            or not 0<=col<cols or not 0<=translation<width):
        raise ArithmeticError("inconsistent secondary chart")
    last = math.ceil(60*width/cy)
    if not 1<=last<96*width:
        raise ArithmeticError("inadmissible Fourier truncation")
    key = ((*root,width),level,cols,last,translation*cols+int(col))

    # Reconstruct exact homogeneous coordinates. The common denominator
    # in lambda is |C z0+D|^4 after clearing both rational center scales.
    X,Y,s = point
    h = geo.L//m
    cr,ci = c*m*X + (c*k+d*h)*s, c*m*Y
    ar,ai = a*m*X + (a*k+b*h)*s, a*m*Y
    den = cr*cr+ci*ci
    re,im = ar*cr+ai*ci,ai*cr-ar*ci
    if F(re,den)!=x or F(im,den)!=y or im!=geo.L*Y*s:
        raise ArithmeticError("inconsistent reduced HNF")
    xx,yy,t = origin((cx,cy))
    integers = ((re*t-xx*den)*den, (im*t-yy*den)*den,
                im*t*(cr*cr-ci*ci), -2*im*t*cr*ci,
                cr*ci*den*yy, -ci*ci*den*yy, den*den*yy)
    scale = math.gcd(*integers)
    try:
        return key,b"".join((x//scale).to_bytes(64,"little",signed=True) for x in integers)
    except OverflowError as exc:
        raise ValueError("experimental Cartesian coordinates exceed signed 512-bit width") from exc


@dataclass
class Layout:
    sheets: list
    bands: list
    charts: list
    rows: bytearray

    def stats(self):
        return {"periods":len(self.sheets), "occupied_bands":len(self.bands),
                "charts":len(self.charts), "rows":len(self.rows)//COORD,
                "eta_points":sum(96*s[-1] for s in self.sheets),
                "frequencies":sum(b[-1] for b in self.bands)}


def layout(center, positions):
    point = origin(center)
    orbit = geo.orbit()
    groups = sheet_orbits.sheets()
    if len({g.matrix for g in groups.values()})!=16 or len(groups)!=216:
        raise ArithmeticError("incomplete period decomposition")

    def locate_block(block):
        return [locate(*orbit[i][1:],center,point) for i in block]

    chunks = [positions[i:i+256] for i in range(0,len(positions),256)]
    blocks = geo.ordered_blocks(chunks,locate_block) if len(chunks)>1 else map(locate_block,chunks)
    slots = {}
    rows = bytearray()
    for block in blocks:
        for key,coords in block:
            rows.extend(struct.pack("<I",slots.setdefault(key,len(slots))))
            rows.extend(coords)
    if len(rows)!=COORD*len(positions) or not slots:
        raise ArithmeticError("incomplete Cartesian layout")
    sheets = sorted({k[0] for k in slots},key=lambda s:(-s[-1],s))
    sheet = {k:i for i,k in enumerate(sheets)}
    # Submit the bands with the longest Fourier expansions first.
    keys = sorted({k[:4] for k in slots},key=lambda k:(-k[3],k))
    bands = [(sheet[s],level,cols,last) for s,level,cols,last in keys]
    band = {k:i for i,k in enumerate(keys)}
    charts = [(band[key[:4]],key[4]) for key in slots]
    return Layout(sheets,bands,charts,rows)


def buffer(data):
    return (ct.c_ubyte*len(data)).from_buffer(data)


def integers(rows,width):
    if any(len(row)!=width for row in rows):
        raise ValueError("incorrect Cartesian input stride")
    return (ct.c_int*(width*len(rows)))(*(v for row in rows for v in row))


class Native:
    def __init__(self,path):
        if sys.byteorder!="little" or ct.sizeof(ct.c_int)!=4:
            raise RuntimeError("expected little-endian int32")
        self.lib = ct.CDLL(str(path.resolve(strict=True)))
        self.call = self.lib.cartesian_jets
        ptr,num,size = ct.c_void_p,ct.c_int,ct.c_size_t
        self.call.argtypes = [ptr,ptr,num,ptr,num,ptr,num,ptr,size,ptr,size,ptr]
        self.call.restype = num
        if (len(form.DIVISORS)!=12 or len(form._QUOTIENTS)!=4
                or any(len(a)!=6 or len(b)!=2 for a,b in form._QUOTIENTS)):
            raise ArithmeticError("unexpected eta formula")
        self.eta = (ct.c_int*44)(*form.DIVISORS,*(i for a,b in form._QUOTIENTS for i in a+b))

    def generate(self, data):
        count = len(data.rows)//COORD
        costs = (ct.c_double*4)()
        raw = bytearray(count*(STRIDE+geo.WIDTH))
        code = self.call(self.eta,integers(data.sheets,5),len(data.sheets),
                         integers(data.bands,4),len(data.bands),integers(data.charts,2),
                         len(data.charts),buffer(data.rows),len(data.rows),
                         buffer(raw),len(raw),costs)
        if code:
            raise ArithmeticError(f"Cartesian Fourier engine rejected input or enclosure ({code})")
        # Remove the interleaved radii in place, advancing toward higher
        # addresses. Each destination ends no later than the current source
        # row, and the slice copies that row before replacing any bytes.
        errors = []
        for i in range(count):
            begin = i*(STRIDE+geo.WIDTH)
            arithmetic = int.from_bytes(raw[begin+STRIDE:begin+STRIDE+geo.WIDTH],"little")
            # 212 rounded components can cost at most 106 units plus ball
            # propagation. Reject any candidate above 256 Q144 units.
            if arithmetic > 256*(U//Q):
                raise ArithmeticError("excessive arithmetic radius")
            errors.append(arithmetic+MODEL)
            raw[i*STRIDE:(i+1)*STRIDE] = raw[begin:begin+STRIDE]
        del raw[count*STRIDE:]
        return (raw,errors),dict(zip(("sample","spectrum","horizontal","transport"),costs))

def literal(center,count):
    """Reuse the existing chart partition and jet editor, excluding durable writes."""
    start = TIMER()
    blocks,unique = q.partition(count,center)
    jobs = list(blocks.values())
    arranged = TIMER()
    matrix = bytearray(count*STRIDE)
    errors = [None]*count
    shard_seconds = 0.

    def accept(index,batch):
        nonlocal shard_seconds
        payload,record = batch
        ids = jobs[index]
        if (len(payload)!=len(ids)*STRIDE or len(record["errors"])!=len(ids)
                or q.sha(payload)!=record["sha256"]):
            raise ArithmeticError("inconsistent literal chart block")
        for j,i in enumerate(ids):
            if not 0<=i<count or errors[i] is not None:
                raise ArithmeticError("duplicate or invalid wire position")
            matrix[i*STRIDE:(i+1)*STRIDE] = payload[j*STRIDE:(j+1)*STRIDE]
            errors[i] = int(record["errors"][j])
        shard_seconds += record["seconds"]

    geo.process_blocks(jobs,lambda numbers:q.jet_part(numbers,center),accept)
    if any(x is None or x<MODEL for x in errors):
        raise ArithmeticError("incomplete or undercharged literal jets")
    return (matrix,errors),{"charts":unique,"blocks":len(jobs),
                           "partition_seconds":arranged-start,"aggregate_shard_seconds":shard_seconds}


def distance(a,b):
    """Outward Q192 bound for the sum of complex Q144 differences."""
    if a==b:
        return 0,0
    differences = [x-y for x,y in zip(geo.decode(a),geo.decode(b),strict=True)]
    total = 0
    for j in range(0,geo.COLUMNS,2):
        n = (differences[j]**2+differences[j+1]**2) << (2*(geo.ERROR_BITS-geo.Q))
        r = math.isqrt(n)
        total += r+(r*r<n)
    return total,sum(x!=0 for x in differences)


def compare_rows(reference,candidate,count):
    for matrix,errors in (reference,candidate):
        if (not count or len(matrix)!=count*STRIDE or len(errors)!=count
                or any(type(e) is not int or not MODEL<=e<1<<192 for e in errors)):
            raise ArithmeticError("incomplete row or radius")
    changed = components = maximum = 0
    for i in range(count):
        part = slice(STRIDE*i,STRIDE*(i+1))
        amount,n = distance(reference[0][part],candidate[0][part])
        if amount>reference[1][i]+candidate[1][i]:
            raise ArithmeticError(f"disjoint Cartesian row enclosures at wire {i}")
        maximum = max(maximum,amount)
        changed += n>0
        components += n
    return {"checked_rows":count, "checked_components":count*geo.COLUMNS,
            "changed_rows":changed, "changed_components":components,
            "max_l1_distance_q192":str(maximum)}


def independent_checks(center,positions,matrices):
    """Direct eta projections and evaluations without secondary geometry."""
    # Radius 3/8 on the 512-point DFT. Cauchy on radius 1/2, with
    # weights (1/4)^j and the complete geometric alias tail.
    ratio = F(3,4)**512
    alias = 4*90**3 * ratio/(1-ratio)
    with ctx.workprec(384):
        points = tuple(3*acb(arb(j)/256).exp_pi_i()/8 for j in range(512))
        y = form._real(center[1])
        largest = arb(0)
        for index in positions:
            _,m,k = geo.orbit()[index]
            h = geo.L//m
            # Reduce the horizontal displacement by the exact period of g.
            z = acb(form._real((m*center[0]+k)/h%1),m*y/h)
            factor = m*y/h

            def evaluate(t):
                return factor*form._newform(z+factor*t)

            transform = acb.dft([evaluate(t) for t in points])
            exact = [x*(arb(2)/3)**j/512 for j,x in enumerate(transform[:106])]
            u = acb(3,4)/5
            edge = evaluate(u/4)
            for matrix,errors in matrices:
                bound_units = arb(errors[index])/U
                digits = geo.decode(matrix[index*STRIDE:(index+1)*STRIDE])
                row = [acb(digits[j],digits[j+1])/Q for j in range(0,geo.COLUMNS,2)]
                mismatch = sum((a-b).abs_upper() for a,b in zip(row,exact,strict=True))
                if not mismatch<=bound_units+form._real(alias):
                    raise ArithmeticError(f"independent projection mismatch at wire {index}")
                largest = max(largest,mismatch.upper())
                value = acb(0)
                for a in reversed(row):
                    value = value*u+a
                if not (edge-value).abs_upper()<=bound_units+form._real(form.TAYLOR_TAIL):
                    raise ArithmeticError(f"disk-edge value mismatch at wire {index}")
        return {"positions":list(positions),"max_discrepancy":str(largest)}


def plan_results(plan,inputs):
    masks = geo.supports(geo.ROWS,len(plan.characters),plan.n,
                         characters=plan.characters,parallel=True)
    results = []
    for jets in inputs:
        coefficients,outer = geo.oracle(geo.ROWS,masks,len(plan.terms),1,jets,
                                        terms=plan.terms,parallel=True)
        outer["error_scope"] = q.analytic_error(masks,len(plan.terms),1,False,outer,plan.terms)
        if (outer["denominator_bits"]!=879 or outer["error_denominator_bits"]!=192
                or outer["error_scope"]["charged_jet_occurrences"]!=geo.SUPPORT*len(plan.terms)):
            raise ArithmeticError("unexpected Cartesian plan coverage")
        results.append({"coefficients_sha256":q.sha(coefficients),"outer":outer})
    a,b = (r["outer"] for r in results)
    square = sum((int(a[key])-int(b[key]))**2 for key in ("real","imag"))
    allowed = (int(a["error_numerator"])+int(b["error_numerator"])) << (879-192)
    if square>allowed*allowed:
        raise ArithmeticError("disjoint signed plan enclosures")
    return dict(zip(("literal","fourier"),results))


def cpu():
    # User plus kernel execution, including completed forked workers.
    return sum(sum(resource.getrusage(who)[:2]) for who in
               (resource.RUSAGE_SELF,resource.RUSAGE_CHILDREN))


def run(config):
    started = TIMER()
    bound()
    plan = geo.parse_plan(config.plan.read_bytes())
    count = config.samples
    out = config.out
    out.mkdir(mode=0o700,parents=True,exist_ok=False)

    def phase(name):
        q.publish(out/"progress.json",q.canonical({"phase":name,"elapsed_seconds":TIMER()-started}))

    phase("literal")
    start,before = TIMER(),cpu()
    baseline,details = literal(plan.center,count)
    details.update(wall_seconds=TIMER()-start,cpu_seconds=cpu()-before)
    phase("fourier")
    start,before = TIMER(),cpu()
    data = layout(plan.center,range(count))
    geometry = TIMER()-start
    backend = Native(config.library)
    candidate,parts = backend.generate(data)
    costs = dict(wall_seconds=TIMER()-start,cpu_seconds=cpu()-before,
                 geometry_seconds=geometry,native_seconds=parts,**data.stats())
    phase("check")
    control = TIMER()
    if details["charts"] is not None and details["charts"]!=costs["charts"]:
        raise ArithmeticError("different number of chart centers")
    comparison = compare_rows(baseline,candidate,count)
    for record,(matrix,radii) in ((details,baseline),(costs,candidate)):
        record.update(matrix_sha256=q.sha(matrix),radius_sha256=q.sha(q.canonical(radii)),
                      max_row_error_q192=str(max(radii)))
    positions = sorted(set(range(min(count,8))) | {count//4,count//2,3*count//4,count-1})
    direct = independent_checks(plan.center,positions,(baseline,candidate))
    checks = TIMER()-control
    calculated = None
    if count==geo.ROWS:
        phase("plan")
        calculated = plan_results(plan,(baseline,candidate))
    source = Path(__file__).resolve().parent
    record = dict(schema="level90-cartesian-comparison.v1",plan_sha256=plan.sha256,
                  rows=count,patterns=len(plan.characters),terms=len(plan.terms),
                  library_sha256=q.file_sha(config.library),
                  sources={name:q.file_sha(source/name) for name in (
                      "chart_fourier.py","chart_fourier.cpp","chart_fourier_transport.hpp",
                      "geometry.py","qualify.py","jet_inputs.py","sheet_orbits.py")},
                  python=sys.version,python_flint=flint.__version__,
                  affinity=len(os.sched_getaffinity(0)),
                  per_row_model=form.MODEL_ERROR,literal=details,fourier=costs,
                  row_comparison=comparison,independent=direct,physical_plan=calculated,
                  check_seconds=checks,plan_seconds=TIMER()-control-checks,
                  parent_peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                  largest_child_peak_kib=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
                  elapsed_seconds=TIMER()-started)
    encoded = q.canonical(record)
    q.publish(out/"report.json",encoded)
    if q.file_sha(out/"report.json")!=q.sha(encoded):
        raise ArithmeticError("comparison report readback mismatch")
    phase("complete")
    return dict(sha256=q.sha(encoded),rows=count,
                literal_seconds=details["wall_seconds"],fourier_seconds=costs["wall_seconds"],
                changed_rows=comparison["changed_rows"],elapsed_seconds=TIMER()-started)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library",type=Path,required=True,help="staged libchart_fourier.so")
    parser.add_argument("--plan",type=Path,required=True,help="private level90-plan.v1")
    parser.add_argument("--out",type=Path,required=True,help="fresh private output directory")
    parser.add_argument("--samples",type=int,default=geo.ROWS,
                        help="8 through 64512. A prefix omits plan contraction.")
    args = parser.parse_args()
    if not 8<=args.samples<=geo.ROWS:
        parser.error("expected 8 to 64512 rows")
    print(json.dumps(run(args),allow_nan=False))


if __name__=="__main__":
    main()
