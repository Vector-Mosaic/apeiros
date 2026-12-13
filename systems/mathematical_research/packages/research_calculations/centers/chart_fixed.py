"""Staging comparison of IFMA Horner transport against the two 320-bit controls."""

from __future__ import annotations

import argparse
from fractions import Fraction as F
import json
import os
from pathlib import Path
import resource
import statistics
import time

if __package__:
    from . import chart_fourier as cf
else:
    import chart_fourier as cf

TIMER = time.perf_counter


def proof():
    """Rational upper bounds in chart_fixed.md for the native fixed transform."""
    cf.bound()
    unit = F(1,1<<180)
    # Per real lane, a product loses <6*B^3 before division by 2^180.
    # A dot product has <=4 signed products and one final floor.
    real = 1 + F(4*6,1<<24)
    local = 512*unit
    if 2*real*106*unit>=local:
        raise ArithmeticError("IFMA residual majorant")
    beta = F(158,1000)
    d, gamma, lam = F(1,4), F(5,9), F(10,9)
    if (beta**2<=F(2,81) or beta+2*unit+F(1,2)>=F(2,3)
            or (gamma+2*unit)/(1-d-2*unit)>=F(3,4)):
        raise ArithmeticError("noncontractive change of variable")
    # M bounds the sum of the absolute computed coefficients of any
    # intermediate polynomial. E bounds its discrepancy from exact arithmetic.
    M,E = 1<<21, F(1,1<<155)
    if (3*((1<<19)+local)>=M or
            3*(F(1,1<<163)+2*unit*M+local)>=E):
        raise ArithmeticError("shift bound")
    second = 1<<24
    if 4*(M+local/(1-d-2*unit))>=second:
        raise ArithmeticError("second Horner magnitude")
    E = 4*(E+(4*unit*second+local)/(1-d))
    M = second
    for _ in range(2):
        M = (M+local)/(1-d-2*unit)
        E = (E+2*unit*M+local)/(1-d)
    E = lam*E + 2*unit*M + local
    M = (lam+2*unit)*M + local
    if M>=1<<27 or E>=F(1,1<<146):
        raise ArithmeticError("IFMA dynamic range or absolute error")
    return M,E


class Fixed(cf.Native):
    def __init__(self,path):
        super().__init__(path)
        available = self.lib.chart_fixed_available
        available.argtypes = []
        available.restype = cf.ct.c_int
        if available() != 1:
            raise RuntimeError("chart-fixed requires x86-64-v4 and AVX-512 IFMA")
        self.lib.cartesian_fixed.argtypes = self.call.argtypes
        self.lib.cartesian_fixed.restype = self.call.restype
        self.call = self.lib.cartesian_fixed


def transport_check(acb,fixed,count):
    """Both Fourier paths share one finite analytic model. Remove that allowance."""
    maximum = 0
    for i in range(count):
        part = slice(cf.STRIDE*i,cf.STRIDE*(i+1))
        discrepancy,_ = cf.distance(acb[0][part],fixed[0][part])
        if discrepancy > acb[1][i]+fixed[1][i]-2*cf.MODEL:
            raise ArithmeticError(f"disjoint transport-only bounds at wire {i}")
        maximum = max(maximum,discrepancy)
    return str(maximum)


def summary(rows):
    return {"matrix_sha256":cf.q.sha(rows[0]),"radius_sha256":cf.q.sha(cf.q.canonical(rows[1])),
            "max_row_error_q192":str(max(rows[1]))}


def plans(plan,routes):
    """Compute the complete signed plan for each independent wire matrix."""
    masks = cf.geo.supports(cf.geo.ROWS,len(plan.characters),plan.n,
                            characters=plan.characters,parallel=True)
    results = {}
    for name,jets in routes.items():
        coefficients,outer = cf.geo.oracle(cf.geo.ROWS,masks,len(plan.terms),1,jets,
                                           terms=plan.terms,parallel=True)
        outer["error_scope"] = cf.q.analytic_error(masks,len(plan.terms),1,False,outer,plan.terms)
        if (outer["denominator_bits"]!=879 or outer["error_denominator_bits"]!=192 or
                outer["error_scope"]["charged_jet_occurrences"]!=cf.geo.SUPPORT*len(plan.terms)):
            raise ArithmeticError("unexpected signed coverage")
        for existing in results.values():
            prior = existing["outer"]
            square = sum((int(prior[key])-int(outer[key]))**2 for key in ("real","imag"))
            allowed = (int(prior["error_numerator"])+int(outer["error_numerator"]))<<(879-192)
            if square>allowed*allowed:
                raise ArithmeticError("disjoint signed plan")
        results[name] = {"coefficients_sha256":cf.q.sha(coefficients),"outer":outer}
    return results


def run(args):
    start = TIMER()
    proof()
    plan = cf.geo.parse_plan(args.plan.read_bytes())
    n = args.samples
    root = args.out
    root.mkdir(parents=True,mode=0o700,exist_ok=False)

    def phase(name):
        cf.q.publish(root/"progress.json",cf.q.canonical({"phase":name,"seconds":TIMER()-start}))

    phase("literal")
    begin,used = TIMER(),cf.cpu()
    literal,details = cf.literal(plan.center,n)
    details.update(wall_seconds=TIMER()-begin,cpu_seconds=cf.cpu()-used,**summary(literal))
    phase("geometry")
    begin,used = TIMER(),cf.cpu()
    data = cf.layout(plan.center,range(n))
    common = dict(wall_seconds=TIMER()-begin,cpu_seconds=cf.cpu()-used,**data.stats())
    if details["charts"] is not None and details["charts"]!=common["charts"]:
        raise ArithmeticError("chart coverage differs")
    backends = {"acb":cf.Native(args.library),"fixed":Fixed(args.library)}
    trials = {k:[] for k in backends}
    rows = {"literal":literal}
    for i in range(args.rounds):
        for name in (("fixed","acb") if i%2 else ("acb","fixed")):
            phase(f"{name}-{i}")
            begin,used = TIMER(),cf.cpu()
            sample,timing = backends[name].generate(data)
            trials[name].append(dict(wall_seconds=TIMER()-begin,cpu_seconds=cf.cpu()-used,
                                     native_seconds=timing))
            if name in rows and sample!=rows[name]:
                raise ArithmeticError("changed matrix or radius across repeated calls")
            rows[name] = sample
            del sample
    results = {}
    for key,calls in trials.items():
        results[key] = dict(**summary(rows[key]),trials=calls,
            median_transport_seconds=statistics.median(t["native_seconds"]["transport"] for t in calls),
            median_with_geometry_seconds=common["wall_seconds"]+statistics.median(t["wall_seconds"] for t in calls),
            median_with_geometry_cpu_seconds=common["cpu_seconds"]+statistics.median(t["cpu_seconds"] for t in calls))
    phase("comparison")
    before = TIMER()
    checks = {a+"_"+b:cf.compare_rows(rows[a],rows[b],n)
              for a,b in (("literal","acb"),("literal","fixed"),("acb","fixed"))}
    checks["max_transport_only_q192"] = transport_check(rows["acb"],rows["fixed"],n)
    positions = sorted(set(range(8)) | {n//4,n//2,3*n//4,n-1})
    direct = cf.independent_checks(plan.center,positions,tuple(rows.values()))
    check_seconds = TIMER()-before
    phase("signed-plan")
    before = TIMER()
    answers = plans(plan,rows) if n==cf.geo.ROWS else None
    folder = Path(__file__).resolve().parent
    record = dict(schema="level90-fixed-transport.v1",rows=n,patterns=len(plan.characters),
                  terms=len(plan.terms),plan_sha256=plan.sha256,library_sha256=cf.q.file_sha(args.library),
                  sources={p:cf.q.file_sha(folder/p) for p in (
                      "chart_fixed.cpp","chart_fixed_prepare.hpp","tensor_oracle.hpp","chart_fixed.py","chart_fourier.cpp",
                      "chart_fourier_transport.hpp","chart_fourier.py","sheet_orbits.py","jet_inputs.py",
                      "qualify.py","geometry.py")},
                  python_flint=cf.flint.__version__,affinity=len(os.sched_getaffinity(0)),
                  literal=details,common_geometry=common,methods=results,comparison=checks,
                  independent=direct,check_seconds=check_seconds,physical_plan=answers,
                  plan_seconds=TIMER()-before,parent_peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                  largest_child_peak_kib=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
                  wall_seconds=TIMER()-start)
    raw = cf.q.canonical(record)
    cf.q.publish(root/"report.json",raw)
    digest = cf.q.sha(raw)
    if digest!=cf.q.file_sha(root/"report.json"):
        raise ArithmeticError("report readback failed")
    phase("complete")
    return {"rows":n,"sha256":digest,"literal_seconds":details["wall_seconds"],
            "transport_seconds":{k:v["median_transport_seconds"] for k,v in results.items()},
            "including_geometry_seconds":{k:v["median_with_geometry_seconds"] for k,v in results.items()},
            "changed_rows":checks["acb_fixed"]["changed_rows"],"seconds":TIMER()-start}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan",required=True,type=Path,help="private level90-plan.v1")
    parser.add_argument("--library",required=True,type=Path,help="staged libchart_fixed.so")
    parser.add_argument("--out",required=True,type=Path,help="fresh private output directory")
    parser.add_argument("--samples",type=int,default=cf.geo.ROWS,
                        help="8–64512 wire positions. A prefix omits plan evaluation.")
    parser.add_argument("--rounds",type=int,default=2,help="paired native rounds, alternating order")
    args = parser.parse_args()
    if args.rounds<=0 or not 8<=args.samples<=cf.geo.ROWS:
        parser.error("require positive rounds and a supported wire count")
    print(json.dumps(run(args),allow_nan=False))


if __name__=="__main__":
    main()
