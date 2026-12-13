"""Group concurrent immutable eight-curve checkpoints under the caller's run lock.

The raw members keep their own checksums, job identities and run binding.
The pack filename pins the directory. The directory describes a contiguous,
exactly sized sequence of those same members, with no second index on disk.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import stat
from struct import Struct
import threading

PACK_NAME = r"[0-9a-f]{64}\.pack"
BLOCK_NAME = (r"(?:0|-?[1-9][0-9]*)\.[38]\.(?:primes|coefficients|omitted)"
              r"\.[1-9][0-9]{0,10}\.[1-9][0-9]{0,10}\.block")
_PENDING = r"\.[0-9a-f]{32}\.pending"
_MAGIC = b"eight1\x00\x00"
_HEADER = Struct("<8sQQ")  # magic, member count, directory bytes after header
_ENTRY = Struct("<BQQ")   # ASCII name bytes, offset from first raw member, member bytes
_MAX_MEMBER = 128 << 20   # same bound as replay.private_read


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _key(name):
    _require(type(name) is str and len(name)<=255 and re.fullmatch(BLOCK_NAME,name),
             "invalid checkpoint name")
    _,_,phase,lo,end,_ = name.split(".")
    _require((2 if phase=="primes" else 1)<=int(lo)<int(end)<=1<<36, "invalid checkpoint bounds")


def _stamp(info, directory=False):
    mode = stat.S_IMODE(info.st_mode)
    if directory:
        private = stat.S_ISDIR(info.st_mode) and mode in (0o500,0o700)
    else:
        private = stat.S_ISREG(info.st_mode) and info.st_nlink==1 and mode in (0o400,0o600)
    _require(private and info.st_uid==os.geteuid(), "expected private checkpoint state")
    return info.st_dev,info.st_ino,info.st_ctime_ns,info.st_mtime_ns,info.st_size


@contextmanager
def _open(name, *, root=None, directory=False):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(name,flags | (os.O_DIRECTORY if directory else 0),dir_fd=root)
    try:
        yield fd,_stamp(os.fstat(fd),directory)
    finally:
        os.close(fd)


class BlockGroups:
    """Scan a private blocks directory once. The read-only index may be forked.

    max_blocks is the plan's upper bound including optional fallback work.
    A writer has exclusive ownership of this directory for its lifetime.
    Each worker waits for durable publication before taking another job.
    """
    def __init__(self, directory, *, max_blocks, writable=False):
        _require(type(max_blocks) is int and max_blocks>=0, "invalid checkpoint plan size")
        self.directory = Path(directory).absolute()
        _require(self.directory.resolve()==self.directory, "expected unlinked block directory")
        self._limit = max_blocks
        self._writer = os.getpid() if writable else None
        self._gate = threading.Condition()
        self._pending, self._active, self._failure = {}, None, None
        self._index, self._packs = {}, 0
        with _open(self.directory,directory=True) as (root,self._root):
            with os.scandir(root) as files:
                for item in files:
                    # A process can die before renaming a private temporary file.
                    if re.fullmatch(_PENDING,item.name):
                        _stamp(item.stat(follow_symlinks=False))
                        continue
                    _require(re.fullmatch(PACK_NAME,item.name), "unexpected checkpoint file")
                    self._scan(root,item.name)
                    self._packs += 1
            _require(self._root==_stamp(os.fstat(root),True), "checkpoint directory changed")

    def _scan(self, root, filename):
        with _open(filename,root=root) as (fd,stamp), os.fdopen(fd,"rb",closefd=False) as f:
            header = f.read(_HEADER.size)
            _require(len(header)==_HEADER.size, "truncated checkpoint directory")
            magic,count,length = _HEADER.unpack(header)
            start = _HEADER.size+length
            _require(magic==_MAGIC and 0<count<=self._limit-len(self._index)
                     and count*_ENTRY.size<=length<=count*(_ENTRY.size+255)
                     and 34*count<=stamp[-1]-start<=_MAX_MEMBER*count,
                     "invalid checkpoint directory size")
            pin = hashlib.sha256(header)
            offset = 0
            for _ in range(count):
                entry = f.read(_ENTRY.size)
                _require(len(entry)==_ENTRY.size, "truncated checkpoint entry")
                n,pos,size = _ENTRY.unpack(entry)
                raw = f.read(n)
                _require(len(raw)==n and f.tell()<=start and pos==offset and 34<=size<=_MAX_MEMBER
                         and start+pos+size<=stamp[-1], "invalid checkpoint offset or length")
                pin.update(entry)
                pin.update(raw)
                name = raw.decode("ascii")
                _key(name)
                _require(name not in self._index, "duplicate checkpoint")
                self._index[name] = filename,stamp,start+pos,size
                offset += size
            _require(f.tell()==start and start+offset==stamp[-1] and filename==pin.hexdigest()+".pack",
                     "corrupt checkpoint directory")
            _require(stamp==_stamp(os.fstat(fd)), "checkpoint pack changed")

    def _healthy(self):
        if self._failure is not None:
            raise RuntimeError("checkpoint publication failed, reopen before reuse") from self._failure

    def __len__(self):
        with self._gate:
            self._healthy()
            if self._active is None:
                _require(self._root==_stamp(self.directory.lstat(),True), "checkpoint directory changed")
            return len(self._index)

    @property
    def packs(self):
        with self._gate:
            self._healthy()
            return self._packs

    def contains(self, name):
        _key(name)
        with self._gate:
            self._healthy()
            return name in self._index

    def read(self, name):
        _key(name)
        with self._gate:
            self._healthy()
            _require(name in self._index, "missing checkpoint")
            filename,expected,pos,size = self._index[name]
        with _open(self.directory,directory=True) as (root,current):
            # Only the writer can add packs while other lanes use the index.
            _require(current==self._root or (self._writer and current[:2]==self._root[:2]),
                     "checkpoint directory changed")
            with _open(filename,root=root) as (fd,stamp):
                _require(stamp==expected, "checkpoint pack changed")
                data = os.pread(fd,size,pos)
                _require(len(data)==size and _stamp(os.fstat(fd))==stamp, "checkpoint pack changed")
                return data

    def publish(self, name, header, body):
        _require(self._writer==os.getpid(), "read-only checkpoint index")
        _key(name)
        _require(type(header) is bytes and type(body) is bytes and len(header)>=34 and
                 header.endswith(b"\n") and len(header)+len(body)<=_MAX_MEMBER, "invalid checkpoint bytes")
        with self._gate:
            self._healthy()
            active = self._active or {}
            _require(name not in self._index and name not in self._pending and name not in active,
                     "duplicate checkpoint")
            _require(len(self._index)+len(active)+len(self._pending)<self._limit,
                     "more checkpoints than planned")
            del active  # waiting lanes must not retain the previous group's buffers
            self._pending[name] = header,body
            # The first available caller takes all the waiting blocks.
            # No timer, collecting thread, or speculative work past a save.
            while self._active and name not in self._index and self._failure is None:
                self._gate.wait()
            self._healthy()
            if name in self._index:
                return
            batch = self._active = self._pending
            self._pending = {}
        try:
            updates,stamp = self._write(batch)
            with self._gate:
                self._index.update(updates)
                self._root = stamp
                self._packs += 1
                self._active = None
                self._gate.notify_all()
        except BaseException as exc:
            with self._gate:
                self._failure = exc
                self._pending.clear()
                self._active = None
                self._gate.notify_all()
            raise

    def _write(self, batch):
        entries = bytearray()
        offset = 0
        for name,(header,body) in batch.items():
            size = len(header)+len(body)
            entries.extend(_ENTRY.pack(len(name),offset,size))
            entries.extend(name.encode("ascii"))
            offset += size
        directory = _HEADER.pack(_MAGIC,len(batch),len(entries))+entries
        filename = hashlib.sha256(directory).hexdigest()+".pack"
        temporary = "."+os.urandom(16).hex()+".pending"
        with _open(self.directory,directory=True) as (root,stamp):
            _require(stamp==self._root, "checkpoint directory changed")
            try:
                os.stat(filename,dir_fd=root,follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise FileExistsError("checkpoint pack exists")
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            fd = os.open(temporary,flags,0o600,dir_fd=root)
            try:
                with os.fdopen(fd,"wb") as f:
                    f.write(directory)
                    for header,body in batch.values():
                        f.write(header)
                        f.write(body)
                    f.flush()
                    os.fsync(fd)
                    os.rename(temporary,filename,src_dir_fd=root,dst_dir_fd=root)
                    os.fsync(root)
                    saved = _stamp(os.fstat(fd))
                    _require(saved[-1]==len(directory)+offset, "short checkpoint pack")
            except BaseException:
                try:
                    os.unlink(temporary,dir_fd=root)
                except FileNotFoundError:
                    pass
                raise
            updated = _stamp(os.fstat(root),True)
        result = {}
        offset = len(directory)
        for name,(header,body) in batch.items():
            size = len(header)+len(body)
            result[name] = filename,saved,offset,size
            offset += size
        return result,updated
