"""Synthetic density sweep for the signed 13-term contraction, staging only."""

from __future__ import annotations

import argparse
import fcntl
from itertools import combinations, product
import json
import math
import os
from pathlib import Path
import resource
import signal
import statistics
import sys
import time

if __package__:
    from . import geometry as geo, signed_cells as cells, cell_controls, cell_native, moments, qualify as q
else:
    import geometry as geo
    import signed_cells as cells
    import cell_controls
    import cell_native
    import moments
    import qualify as q

AXES = (8,8,12,84)
TYPES = (4,28,66,3486)
POPULATION = math.prod(TYPES)
STRIDE = sum(AXES) + cells.WIDTH
RANK = 3


def roots(p):
    """Quadratic characters with two distinct projective zeros, up to sign."""
    vectors = []
    points = [(1,x) for x in range(p)] + [(0,1)]
    for first,second in combinations(range(p+1),2):
        row = []
        for u,v in points:
            left = u if first==p else v - first*u
            right = u if second==p else v - second*u
            row.append(geo.character(p,left*right))
        sign = next(x for x in row if x)
        vectors.append(tuple(sign*x for x in row))
    return vectors


def local_factors():
    at_two = []
    for t, sign in product(range(2),(1,-1)):
        vector = [0]*8
        vector[t],vector[t+2],vector[t+4],vector[t+6] = 1,sign,-1,-sign
        at_two.append(tuple(vector))
    axes = (at_two,roots(7),roots(11),roots(83))
    for group,width,count,active in zip(axes,AXES,TYPES,(4,6,10,82)):
        if len(set(group)) != count or len(group) != count:
            raise ArithmeticError("incomplete synthetic factor family")
        for vector in group:
            if (len(vector) != width or vector.count(0) != width-active or sum(vector)
                    or next(x for x in vector if x) != 1):
                raise ArithmeticError("invalid synthetic local sign")
    return axes


def horner(coefficients, x, y):
    """Return 32^12 times the Gaussian-integer polynomial at (x+i y)/32."""
    a,b = coefficients[-2:]
    for k in range(11,-1,-1):
        shift = 5*(12-k)
        a,b = (a*x-b*y + (coefficients[2*k]<<shift),
               a*y+b*x + (coefficients[2*k+1]<<shift))
    return a,b


class Fixture:
    """A known separable sum with full-width, position-dependent coefficients."""

    def __init__(self, seed):
        self.seed = seed
        self.factors = local_factors()
        self.signs = [[bytes(x & 255 for x in vector) for vector in group] for group in self.factors]
        # Four keyed Feistel rounds permute 26-bit values. Re-enter the
        # permutation outside the exact domain until it returns to the set.
        self.shuffle = [[geo.mix(seed+j*8192+x) & 8191 for x in range(8192)] for j in range(4)]
        self.spatial, self.polynomials, self.local, self.samples = [],[],[],[]
        for rank in range(RANK):
            base = geo.mix(seed+33541+rank)
            axes = [[2*(geo.mix(base+axis*128+x)%16)-15 for x in range(width)]
                    for axis,width in enumerate(AXES)]
            coefficients = tuple((((geo.mix(base+1024+2*k)<<64)|geo.mix(base+1025+2*k))
                                  - (1<<127)) >> (2*(k//2)) for k in range(cells.COMPONENTS))
            self.spatial.append(axes)
            self.polynomials.append(coefficients)
            self.local.append([[sum(a*b for a,b in zip(vector,axis)) for vector in group]
                               for axis,group in zip(axes,self.factors)])
            self.samples.append([horner(coefficients,x,y)
                                 for x,y in product(range(-15,16),repeat=2)])

    def pattern(self, index):
        if not 0 <= index < POPULATION:
            raise ValueError("synthetic selector index")
        while True:
            left,right = divmod(index,8192)
            for box in self.shuffle:
                left,right = right,left ^ box[right]
            index = left*8192+right
            if index < POPULATION:
                break
        d,t = divmod(index,66)
        d,b = divmod(d,28)
        d,a = divmod(d,4)
        return a,b,t,d

    def table(self):
        # Each coordinate is < 3*15^4*2^127 < 2^145. Independent
        # 192-bit places therefore survive the packed linear construction.
        packed = [sum(x << (192*j) for j,x in enumerate(h)) for h in self.polynomials]
        table = bytearray()
        for position in product(*(range(n) for n in AXES)):
            value = 0
            for axes,h in zip(self.spatial,packed):
                value += h*math.prod(v[t] for v,t in zip(axes,position))
            table.extend(cell_controls.unpack(value))
        return table

    def label(self, number):
        # |8w|² <= 450/1024 < 64/145. Amplitude has each component
        # bounded by 2^-12. The fixed calculation has no analytic tail.
        x,y = divmod(geo.mix(self.seed+2*number+42000)%961,31)
        z = geo.mix(self.seed+2*number+42001)
        return x-15,y-15,(z & 0x1fffff)-(1<<20),((z>>21)&0x1fffff)-(1<<20)

    def block(self, job, patterns):
        payload = bytearray()
        ids = []
        real = imag = positive = 0
        for label in job:
            key = self.pattern(label%patterns)
            if label < patterns:
                ids.append(key)
            for axis,k in zip(self.signs,key):
                payload.extend(axis[k])
            x,y,u,v = self.label(label)
            positive += u > 0
            # Encode each occurrence directly by successive powers.
            a,b = u,v
            for degree in range(cells.DEGREES):
                shift = 144-32-5*degree
                payload.extend((a<<shift).to_bytes(24,"little",signed=True))
                payload.extend((b<<shift).to_bytes(24,"little",signed=True))
                a,b = x*a-y*b,x*b+y*a

            # Independent complete control. The tensor contraction equals
            # a product of four tiny scalar sums for each separable term.
            # Evaluate each rank polynomial by Horner before applying phase.
            k = (x+15)*31+(y+15)
            for local,samples in zip(self.local,self.samples):
                weight = math.prod(axis[j] for axis,j in zip(local,key))
                a,b = samples[k]
                real += weight*(a*u-b*v)
                imag += weight*(a*v+b*u)
        return payload, ids, real<<52, imag<<52, positive

    def coefficients(self, job):
        """Independent signed sum for every digit, before applying moments."""
        signs,expected = bytearray(),bytearray()
        for i in job:
            key = self.pattern(i)
            for axis,k in zip(self.signs,key):
                signs.extend(axis[k])
            weights = [math.prod(axis[j] for axis,j in zip(local,key)) for local in self.local]
            # Ordinary signed integers on each component, without the balanced
            # packing or cross-column carries of either physical implementation.
            for column in zip(*self.polynomials):
                value = sum(x*y for x,y in zip(column,weights))
                expected.extend(value.to_bytes(24,"little",signed=True))
        return signs,expected


def prepare(fixture, patterns, copies):
    count = patterns*copies
    body = bytearray(STRIDE*count)
    ids = [None]*patterns
    jobs = [range(i,min(i+1024,count)) for i in range(0,count,1024)]
    seen = set()
    real = imag = positive = 0

    def accept(index, batch):
        nonlocal real, imag, positive
        raw,keys,x,y,signs = batch
        job = jobs[index]
        if (index in seen or len(raw) != STRIDE*len(job)
                or len(keys) != max(0,min(job.stop,patterns)-job.start)):
            raise ArithmeticError("incomplete synthetic label shard")
        seen.add(index)
        body[job.start*STRIDE:job.stop*STRIDE] = raw
        if keys:
            ids[job.start:job.start+len(keys)] = keys
        real += x
        imag += y
        positive += signs

    geo.process_blocks(jobs, lambda job: fixture.block(job,patterns), accept, lambda: q.stopping)
    if q.stopping:
        raise InterruptedError()
    if len(seen)!=len(jobs) or None in ids or len(set(ids))!=patterns:
        raise ArithmeticError("duplicate or missing synthetic pattern")
    expected = {"real":str(real),"imag":str(imag),"denominator_bits":288}
    return body, ids, expected, positive


def one(config, state, kernel, fixture, table, count):
    start = time.perf_counter()
    state.progress(f"prepare-{count}")
    body, ids, expected, positive = prepare(fixture,count,config.copies)
    prepared = time.perf_counter()
    state.progress(f"measure-{count}")
    result = kernel.measure(table,body,config.trials)
    measured = time.perf_counter()
    moments.verify_trials(result,range(config.copies*count),ids,config.trials,expected)
    record = {"patterns":count, "copies":config.copies, "positive_real_weights":positive,
              "target":expected, "body_sha256":q.sha(body), "body_bytes":len(body),
              "native":result, "prepare_with_oracle_seconds":prepared-start,
              "native_seconds":measured-prepared, "seconds":time.perf_counter()-start,
              "process_peak_kib":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}
    return record


def wire_order(table):
    wire = bytearray(len(table))
    width = cells.WIDTH
    for i,slot in enumerate(moments.layout()):
        wire[width*i:width*(i+1)] = table[width*slot:width*(slot+1)]
    return wire


def oracle_case(config, state, kernel, fixture, wire, count):
    start = time.perf_counter()
    state.progress(f"coefficients-{count}")
    jobs = [range(i,min(i+1024,count)) for i in range(0,count,1024)]
    signs,expected = bytearray(112*count),bytearray(cells.WIDTH*count)
    seen = set()

    def accept(index, batch):
        part,values = batch
        job = jobs[index]
        if index in seen or len(part)!=112*len(job) or len(values)!=cells.WIDTH*len(job):
            raise ArithmeticError("incomplete coefficient shard")
        seen.add(index)
        signs[112*job.start:112*job.stop] = part
        expected[cells.WIDTH*job.start:cells.WIDTH*job.stop] = values

    geo.process_blocks(jobs, fixture.coefficients, accept, lambda: q.stopping)
    if q.stopping:
        raise InterruptedError()
    if len(seen)!=len(jobs):
        raise ArithmeticError("missing coefficient shard")
    prepared = time.perf_counter()
    methods = ("direct","shared") if config.oracle=="both" else (config.oracle,)
    samples = {mode:[] for mode in methods}
    for trial in range(config.trials):
        for mode in (methods[::-1] if trial%2 else methods):
            if q.stopping:
                raise InterruptedError()
            state.progress(f"{mode}-{count}-{trial}")
            output = bytearray([0xa5])*len(expected)
            begin = time.perf_counter()
            kernel.physical_sums(wire,signs,output,direct=mode=="direct")
            samples[mode].append(time.perf_counter()-begin)
            if output != expected:
                first = next(i for i,(a,b) in enumerate(zip(output,expected)) if a!=b)
                raise ArithmeticError(f"{mode} coefficient mismatch at pattern {first//cells.WIDTH}")
            del output
    return {"patterns":count, "signs_sha256":q.sha(signs),
            "coefficient_sha256":q.sha(expected), "coefficient_bytes":len(expected),
            "native":{"trials":samples,"median_seconds":{k:statistics.median(v)
                                                        for k,v in samples.items()}},
            "prepare_with_oracle_seconds":prepared-start,"seconds":time.perf_counter()-start,
            "process_peak_kib":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}


def compare(config):
    start = time.perf_counter()
    kernel = cell_native.Kernel(config.library)
    fixture = Fixture(config.seed)
    table = fixture.table()
    binding = {"schema":"synthetic-disk-density.v1","seed":config.seed,"patterns":config.patterns,
               "copies":config.copies,"trials":config.trials,"blocks":{},"table_sha256":q.sha(table),
               "binary":q.file_sha(config.library),"source":{
                   name:q.file_sha(Path(__file__).with_name(name)) for name in
                   ("density.py","geometry.py","moments.cpp","moments.py","cell_native.py",
                    "signed_cells.py","cell_controls.py","qualify.py")}}
    selected = one
    if config.oracle:
        selected = oracle_case
        table = wire_order(table)
        binding.update(schema="synthetic-disk-oracle.v1", oracle=config.oracle, wire_sha256=q.sha(table))
        for name in ("cell_oracle.cpp", "tensor_oracle.hpp"):
            binding["source"][name] = q.file_sha(Path(__file__).with_name(name))
    keys = [f"patterns-{n}" for n in config.patterns]
    state = q.Checkpoints(config.out,binding,keys)
    try:
        for n,key in zip(config.patterns,keys):
            if q.stopping:
                raise InterruptedError()
            if key not in state.done:
                state.save(key,selected(config,state,kernel,fixture,table,n))
        report = {"schema":binding["schema"],"run":state.identity,"cases":[state.done[k] for k in keys]}
        raw = q.canonical(report)
        q.publish(config.out/"report.json",raw)
        print(json.dumps({"sha256":q.sha(raw),"resumed_steps":state.initial,
                          "elapsed_seconds":time.perf_counter()-start}))
    except InterruptedError:
        state.progress("stopped")
        raise
    except Exception as exc:
        state.progress("failed",type(exc).__name__)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--patterns", type=int, nargs="+", required=True,
                        help="one or more distinct selector counts (up to 25768512 each)")
    parser.add_argument("--copies", type=int, default=1, help="independent moment labels per selector")
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--trials", type=int, default=2)
    parser.add_argument("--oracle", choices=("direct","shared","both"),
                        help="benchmark the physical checker on unique selectors without moments")
    config = parser.parse_args()
    if (not 0 <= config.seed < (1<<64) or config.copies<=0 or not 0 < config.trials < (1<<32)
            or len(set(config.patterns)) != len(config.patterns) or min(config.patterns)<=0
            or max(config.patterns)>POPULATION or max(config.patterns)*config.copies>=1<<31):
        parser.error("invalid density, count, trial or seed")
    if config.oracle and config.copies!=1:
        parser.error("physical checks have one output per distinct selector, use --copies 1")
    signal.signal(signal.SIGTERM, q.request_stop)
    signal.signal(signal.SIGINT, q.request_stop)
    config.out.mkdir(mode=0o700,parents=True,exist_ok=True)
    if config.out.is_symlink():
        raise ValueError("use a private local output directory")
    handle = os.open(config.out,os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(handle,fcntl.LOCK_EX | fcntl.LOCK_NB)
        compare(config)
    finally:
        os.close(handle)


if __name__=="__main__":
    try:
        main()
    except InterruptedError:
        sys.exit(75)
