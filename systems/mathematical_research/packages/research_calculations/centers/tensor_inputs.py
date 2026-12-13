"""Compact level-90 inputs and an independent full-column GMP checker."""
from __future__ import annotations

import array
from contextlib import contextmanager
import ctypes
from functools import cache
import hashlib
import mmap
import multiprocessing
import os
import stat
import struct
import sys

if __package__:
    from . import geometry as geo
else:
    import geometry as geo


WIDTH = 8 + 8 + 12 + 84
STRIDE = geo.COLUMNS * geo.WIDTH
SIZES = (4, 6, 10, 82)


def encode(plan):
    """Represent each signed support by the exact four local characters."""
    @cache
    def factor(q, slope, c):
        # j*u + n*(y-b*u) = (j-n*b)*u + n*y.
        values = geo._character_weights(q, (slope, 0, c), plan.n)
        return bytes(v & 255 for v in values)

    raw = bytearray()
    moduli = geo.MODULI
    for j, b, c in plan.characters:
        slope = j - plan.n*b
        for q in moduli:
            raw.extend(factor(q, slope % q, c % q))
    return raw


def check_characters(plan, masks):
    """Use alternative line representatives and actual square sets."""
    if len(masks) != WIDTH*len(plan.characters):
        raise ArithmeticError("compact character count mismatch")
    moduli = (8, 7, 11, 83)
    inverses = {q: pow(plan.n, -1, q) for q in moduli}
    positive = {q: {x*x % q for x in range(1, q)} for q in moduli[1:]}
    positive[8] = {1, 3}

    @cache
    def control(q, ratio, c):
        # Use (X,Y) = (3,3t) at 2, (-1,-t) at an odd prime,
        # and (0,-1) at infinity. Scaling by a unit contributes a
        # square. Here ratio = j/n-b and U=X-cY.
        scale = 3 if q == 8 else -1
        parts = bytearray()
        for t in range(q + (q != 8)):
            x, y = (0, -1) if t == q else (scale, scale*t)
            u = x - c*y
            r = plan.n*u*(y + ratio*u) % q
            inactive = not r or (q == 8 and not r % 2)
            parts.append(0 if inactive else 1 if r in positive[q] else 255)
        if len(parts)-parts.count(0) != SIZES[moduli.index(q)]:
            raise ArithmeticError("wrong local support size")
        return bytes(parts)

    offset = 0
    for j, b, c in plan.characters:
        for q in moduli:
            v = control(q, (j*inverses[q]-b) % q, c % q)
            if not masks.startswith(v, offset):
                raise ArithmeticError("compact support disagrees with the control")
            offset += len(v)
    if offset != len(masks):
        raise ArithmeticError("incomplete local character coverage")


def write_header(stream, patterns, masks):
    if len(masks) != WIDTH*patterns:
        raise ValueError("wrong compact mask width")
    stream.write(struct.pack("<8s4I", b"RHMATH01", 4, patterns, geo.ROWS, geo.COLUMNS))
    stream.write(masks)


def _oracle(library, values, errors, plan, masks, output, sums):
    """Load OpenMP only in an isolated child and rederive all masks."""
    check_characters(plan, masks)
    native = ctypes.CDLL(str(library))
    if not native.chart_fixed_available():
        raise RuntimeError("unsupported fixed chart processor")
    operation = native.c90_verify_oracle
    pointer, size = ctypes.c_void_p, ctypes.c_size_t
    operation.argtypes = [pointer, size, pointer, pointer, size, pointer, size, pointer, pointer]
    operation.restype = ctypes.c_int
    inverse = array.array("H", geo.projective_inverse())
    radii = array.array("Q", errors)
    if inverse.itemsize != 2 or radii.itemsize != 8 or sys.byteorder != "little":
        raise ValueError("unsupported physical row representation")

    def address(buf):
        return ctypes.addressof(ctypes.c_char.from_buffer(buf))

    rc = operation(address(values), len(values), address(inverse), address(masks),
                   len(masks)//WIDTH, address(output), len(output), address(radii), address(sums))
    if rc:
        raise ArithmeticError(f"independent full-column check failed ({rc})")


class Columns:
    """Decode only the signed 192-bit coefficients needed by each moment worker."""
    def __init__(self, data):
        self.data = data

    def __len__(self):
        return len(self.data)//STRIDE

    def __getitem__(self, index):
        if not 0 <= index < len(self):
            raise IndexError(index)
        return geo.decode(self.data[index*STRIDE:(index+1)*STRIDE])


@contextmanager
def watch_writes(path):
    """Reject ordinary writes even if they share a filesystem timestamp."""
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
    if fd < 0:
        raise OSError(ctypes.get_errno(), "cannot observe tensor answer")
    try:
        # Linux IN_DONT_FOLLOW, IN_MODIFY, IN_ATTRIB, IN_CLOSE_WRITE,
        # IN_DELETE_SELF and IN_MOVE_SELF. An overflow also invalidates the run.
        if libc.inotify_add_watch(fd, os.fsencode(path), 0x02000c0e) < 0:
            raise OSError(ctypes.get_errno(), "cannot watch tensor answer")
        yield
        try:
            os.read(fd, 4096)
        except BlockingIOError:
            pass
        else:
            raise ArithmeticError("tensor answer changed during comparison")
    finally:
        os.close(fd)


@contextmanager
def checked_matrix(answer, length):
    """Keep one private version open for the digest, exact comparison and moments."""
    def snapshot(info):
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ArithmeticError("tensor answer must be one private file")
        return info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns

    original = answer.lstat()
    version = snapshot(original)
    if length <= 0 or original.st_size != length:
        raise ArithmeticError("tensor answer size differs")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with watch_writes(answer), os.fdopen(os.open(answer, flags), "rb") as stream:
        if snapshot(os.fstat(stream.fileno())) != version:
            raise ArithmeticError("tensor answer replaced before comparison")
        # ctypes needs an addressable buffer. This private view has no write
        # access to the file. The native checker takes a pointer to const.
        with mmap.mmap(stream.fileno(), length, access=mmap.ACCESS_COPY) as data:
            yield data
        if snapshot(answer.lstat()) != version or snapshot(os.fstat(stream.fileno())) != version:
            raise ArithmeticError("tensor answer changed during comparison")


def finish(digest, exact, observed):
    if observed != exact:
        raise ArithmeticError("tensor outer result disagrees with independent control")
    response = digest.hexdigest()
    digest.update(exact)
    return response, digest.hexdigest()


def verify(plan, masks, jets, library, answer, observed, canonical):
    """Check each coefficient and positive charge before using the mapped result."""
    count = len(plan.characters)
    values, errors = jets
    if (not count or len(values) != geo.ROWS*STRIDE or len(errors) != geo.ROWS
            or not all(type(e) is int and 0 <= e < 1 << 64 for e in errors)):
        raise ValueError("invalid full rows or radii")
    with checked_matrix(answer, count*STRIDE) as output:
        with mmap.mmap(-1, 16*count) as sums:
            worker = multiprocessing.get_context("fork").Process(
                target=_oracle, args=(library, values, errors, plan, masks, output, sums))
            worker.start()
            try:
                # Digest and independent reconstruction share only read access.
                digest = hashlib.sha256(output)
                worker.join()
                if worker.exitcode != 0:
                    raise ArithmeticError(f"independent checker exited {worker.exitcode}")
            finally:
                if worker.is_alive():
                    worker.terminate()
                    worker.join()
                worker.close()
            bounds = [int.from_bytes(sums[i:i+16], "little") for i in range(0, len(sums), 16)]
        # Drop our page mappings before forking moment workers. Each worker
        # reads only the rows it needs from the same checked, cached file.
        output.madvise(mmap.MADV_DONTNEED)
        outer = geo.direct(Columns(output), bounds, len(plan.terms), 0, terms=plan.terms)
        exact = canonical({k: outer[k] for k in ("real", "imag", "denominator_bits")})
        response, checked = finish(digest, exact, observed)
    return outer, response, checked
