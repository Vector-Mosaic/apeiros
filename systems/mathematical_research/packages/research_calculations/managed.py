"""Local CPU range progress and receipts. No Host installation is assumed."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import signal
import stat
import tempfile
import time

if __package__:
    from .assess import require
    from .choice import encode, identity
else:
    from assess import require
    from choice import encode, identity

PROGRESS = "apeiros.local.progress.v1"
STATE = "apeiros.local.receipt.v1"
BOOTSTRAP = """import runpy,sys
from pathlib import Path
script = Path(sys.argv[1])
sys.path[:0] = [str(script.parent), str(script.parents[1] / 'python')]
sys.argv = sys.argv[1:]
runpy.run_path(str(script), run_name='__main__')
"""


def private(path: Path, *, leaf=False) -> Path:
    require(path.is_absolute() and path.is_relative_to(Path.cwd()) and path != Path.cwd()
            and path.resolve() == path and not path.is_symlink(), "expected a private canonical path")
    require(path.parent.is_dir(), "missing workspace directory")
    if leaf:
        require(stat.S_ISREG(path.stat().st_mode), "expected a regular workspace file")
    return path


def sync(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish(path, data, *, replace=False):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as fd:
        temp = Path(fd.name)
        try:
            fd.write(encode(data))
            fd.flush()
            os.fsync(fd.fileno())
            if replace:
                os.replace(temp, path)
            else:
                os.link(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    sync(path.parent)


def file_row(path):
    private(path, leaf=True)

    def snapshot():
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode), "unexpected output type")
        return info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns

    before = snapshot()
    observed = identity(path)
    require(snapshot() == before, "output changed while hashing")
    return {"path": str(path), "size": before[2], "identity": observed}


def declared_file(work, name, path, item):
    require(isinstance(path, str) and not Path(path).is_absolute(), "use a relative input file")
    original = private(Path.cwd() / path, leaf=True)
    selected = work / (name + ".txt")
    digest = hashlib.sha256()
    with original.open("rb") as source, selected.open("xb") as dest:
        while chunk := source.read(1 << 20):
            digest.update(chunk)
            dest.write(chunk)
    require("sha256:" + digest.hexdigest() == item["identity"], "declared input bytes differ")
    selected.chmod(0o400)
    return str(selected)


def basis(spec):
    return {"program": spec["sourceIdentity"], "parameters": spec["parameters"],
            "materials": [row["identity"] for row in spec["inputs"]]}


def checkpoint_source(spec):
    """Validate the original basis and location. The consuming reader checks the payload hash."""
    prior, delivered = spec["resumeFrom"], spec["resumeMaterials"]
    if prior is None:
        require(delivered is None, "missing predecessor")
        return None
    require(prior["runToken"] != spec["runToken"] and prior["sourceIdentity"] == spec["sourceIdentity"],
            "unexpected predecessor")
    previous = prior["progress"]
    require(previous["calculationBinding"] == binding(spec), "changed inputs, package or parameters")
    original, = prior["files"]
    path = original["path"]
    if delivered is not None:
        entry, = delivered["files"]
        require(entry["sourcePath"] == path and entry["identity"] == original["identity"]
                and entry["size"] == original["size"], "delivery differs")
        path = entry["path"]
    source = private(Path(path), leaf=True)
    require(source.stat().st_size == original["size"], "checkpoint size differs")
    return source, original, previous


def binding(spec):
    return "sha256:" + hashlib.sha256(encode(basis(spec))).hexdigest()


class Monitor:
    def __init__(self, state, path):
        self.state = state
        self.path = path
        self.started = time.monotonic()
        self.initial = 0
        self.latest = {"completed": 0, "total": 1, "unit": "setup"}
        self.stopping = False
        self.sent = False
        self.published = False

    def stop(self, *_):
        self.stopping = True

    def sample(self, *, failure=None):
        row = dict(self.latest, initialCompleted=0 if self.latest["unit"] == "setup" else self.initial,
                   elapsedSeconds=time.monotonic() - self.started)
        if failure:
            row["failureCode"] = failure
        record = {k: self.state[k] for k in ("calculationId", "runToken", "sourceIdentity")}
        record.update(row, schemaVersion=PROGRESS)
        publish(self.path, record, replace=self.published)
        self.published = True
        return row

def receipt(spec, destination, row, files, code, *, expected=None, scope=None):
    params = spec["parameters"]
    require(params["operation"] == "range" and scope, "missing range scope")
    data = {k: spec[k] for k in ("calculationId", "runToken", "sourceIdentity", "parameters", "inputs")}
    data.update(schemaVersion=STATE, revision=1, disposition="saved" if code == 75 else "completed",
                exitCode=code, files=[file_row(path) for path in files],
                progress=dict(row, calculationBinding=binding(spec), mathematicalScope=scope),
                resumedFrom=spec["resumeFrom"], resumedMaterials=spec["resumeMaterials"],
                continuation=("Run this exact package and parameters with the saved basis, new token and "
                              "fresh output paths. Supply verified delivery if the workspace changed."
                              if code == 75 else None))
    if expected:
        # Compare the identities actually delivered. Hashing separately here
        # would both reread large matrices and let the two snapshots differ.
        delivered = {Path(item["path"]): item["identity"] for item in data["files"]}
        require(all(delivered.get(path) == value for path, value in expected.items()),
                "receipt payload differs from checked calculation")
    publish(destination, data)
    print(json.dumps(dict(disposition=data["disposition"], stateReceiptPath=str(destination),
                          progress=data["progress"], files=data["files"])))
    return code


def begin(spec):
    os.umask(0o077)
    require(all(type(spec[k]) is str and spec[k] for k in ("calculationId", "runToken", "sourceIdentity")),
            "invalid managed binding")
    progress = private(Path(spec["progress"]["reference"]))
    destination = private(Path(spec["stateReceiptPath"]))
    require(spec["progress"]["identity"] == PROGRESS and progress != destination and
            not progress.exists() and not destination.exists(), "use fresh progress and receipt paths")
    monitor = Monitor(spec, progress)
    signal.signal(signal.SIGINT, monitor.stop)
    signal.signal(signal.SIGTERM, monitor.stop)
    return spec, destination, monitor
