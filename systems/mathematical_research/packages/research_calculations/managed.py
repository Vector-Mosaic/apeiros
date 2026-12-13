"""Managed calculation adapter. Executes a closed set of installed guest programs."""
from __future__ import annotations

import errno
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import time

if __package__:
    from .assess import require
    from .choice import encode, identity
    from .eight.block_groups import BLOCK_NAME, PACK_NAME
else:
    from assess import require
    from choice import encode, identity
    from eight.block_groups import BLOCK_NAME, PACK_NAME

ROOT = Path(__file__).resolve().parent
PROGRESS = "workstation_control.rh_calculation_progress.v1"
STATE = "workstation_control.rh_calculation_state.v1"
FIRST_DERIVATIVE = (
    "First derivative L'(E,1) only, root number -1. Degree 3 or 8 selects the Taylor polynomial. "
    "Neither setting evaluates a second or third derivative. An interval containing zero is inconclusive."
)
FINITE_CENTER = (
    "Finite signed level-90 sum over the supplied terms, including arithmetic and Taylor error. "
    "Outer quadrature and the complete derivative require separate justification."
)
CONTROL_CENTER = "Generated level-90 control for measurement. Its synthetic terms have no research conclusion."
# Only committed, domain-specific members can cross a saved-state boundary.
MEMBERS = {
    "level90": re.compile(r"binding\.json|partial/jet-\d+\.(?:json|q144)"),
    "eight": re.compile(r"run\.json|blocks/" + BLOCK_NAME),
}
GROUPED_EIGHT = re.compile(r"run\.json|blocks/" + PACK_NAME)
BATCH_MEMBERS = re.compile(
    r"binding\.json|partial/center-\d+\.json|active/(?:binding\.json|partial/jet-\d+\.(?:json|q144))")
PARALLEL_MEMBERS = re.compile(
    r"binding\.json|part-(?:0|[1-9][0-9]*)/(?:binding\.json|partial/center-0\.json|"
    r"active/(?:binding\.json|partial/jet-(?:0|[1-9][0-9]*)\.(?:json|q144)))")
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


CHART_LIBRARY = "lib/libchart_fixed.so"


def jet_methods(manifest):
    methods = ["literal"]
    if manifest and any(item["path"] == CHART_LIBRARY for item in manifest["files"]):
        methods.append("chart-fixed")
    return methods


def projected_available(manifest):
    required = {CHART_LIBRARY, "bin/project-cpu", "lib/libproject_oracle.so", "centers/projected.py",
                "centers/project_inputs.py", "centers/project_histogram.py"}
    return bool(manifest) and required.issubset(item["path"] for item in manifest["files"])


def plan_counts(path, declared):
    """Check coverage after the numerical owner has validated the exact plan.

    An accepted plan has only integer values below characters and terms,
    with one j per character and one pattern per term. Avoid materializing
    millions of Python dictionaries a second time just to count them.
    Escaped field names require JSON decoding.
    """
    raw = path.read_bytes()
    require("sha256:" + hashlib.sha256(raw).hexdigest() == declared, "center input changed")
    if b"\\" not in raw:
        return raw.count(b'"j"'), raw.count(b'"pattern"')
    obj = json.loads(raw)
    return len(obj["characters"]), len(obj["terms"])


def check_projection(request, response, occurrences, record):
    projection, outer = record["projection"], record["outer"]
    with request.open("rb") as f:
        header = f.read(24)
    require(len(header) == 24, "incomplete projection header")
    magic, operation, count, groups, heads = struct.unpack("<8s4I", header)
    require(magic == b"RHMATH01" and operation == 5 and count == occurrences
            and 0 < heads <= groups <= count
            and request.stat().st_size == 24 + 64512*212*24 + 16*(heads+groups) + 32*count
            and projection["schema"] == "level90-projected.v1"
            and projection["operation"] == operation and projection["group_size"] == 256
            and projection["plan_sha256"] == record["plan_sha256"]
            and projection["blocks"] == (count+255)//256
            and response.stat().st_size == projection["response_bytes"] == projection["blocks"]*256
            and outer["denominator_bits"] == 879 and outer["error_denominator_bits"] == 192
            and int(outer["error_numerator"]) >= 0, "projected coverage or enclosure differs")


def parallel_batch(parameters, manifest):
    require(set(parameters) <= {"operation", "calculationPackage", "batch", "jetMethod", "parallelCenters"}
            and parameters["operation"] == "level90" and isinstance(parameters.get("batch"), str)
            and parameters.get("jetMethod", "literal") in jet_methods(manifest),
            "declare one ordered center batch without single-center controls")
    selected = parameters.get("parallelCenters", False)
    require(type(selected) is bool and (not selected or parameters.get("jetMethod") == "chart-fixed"),
            "parallelCenters requires a chart-fixed batch")
    return selected


def shapes(spec, work, run, manifest=None):
    parameters, inputs = spec["parameters"], spec["inputs"]
    operation = parameters["operation"]
    common = {"operation", "calculationPackage"}
    require(isinstance(inputs, list) and operation in MEMBERS, "unknown managed operation or inputs")
    if operation == "level90":
        method = parameters.get("jetMethod", "literal")
        require(method in jet_methods(manifest), "jet method unavailable")
        native = ["--jet-library", str(ROOT / CHART_LIBRARY)] if method == "chart-fixed" else []
        if "jetMethod" in parameters:
            require("plan" in parameters or "batch" in parameters, "jetMethod requires a full plan or batch")
            common.add("jetMethod")
        if "batch" in parameters:
            parallel = parallel_batch(parameters, manifest)
            require(len(inputs) == 1, "declare one ordered center batch")
            path = declared_file(work, "batch", parameters["batch"], inputs[0])
            program = "centers/parallel_stream.py" if parallel else "centers/stream.py"
            return (program, ["--batch", path, "--out", str(run),
                              "--binary", str(ROOT / "bin/contract"), *native]), None
        require(set(parameters) <= common | {"samples", "compare", "patterns", "emitFolded", "reuse", "plan",
                                             "contraction"},
                "wrong level90 fields")
        supplied = [name for name in ("plan", "reuse") if name in parameters]
        require(len(inputs) == len(supplied), "declare the center plan, then the comparison report, when supplied")
        count = parameters["samples"]
        compare = parameters.get("compare", False)
        require(type(count) is int and 8 <= count <= 64512 and type(compare) is bool,
                "invalid level90 sample count or comparison")
        args = ["--out", str(run), "--binary", str(ROOT / "bin/contract"),
                "--profile", "jet", "--samples", str(count), *native]
        if "plan" in parameters:
            require(count == 64512 and "patterns" not in parameters, "use a complete orbit with a supplied plan")
            args.extend(["--plan", declared_file(work, "center", parameters["plan"], inputs[0])])
        if "contraction" in parameters:
            choice = parameters["contraction"]
            require("plan" in parameters and choice in ("sparse-fused", "folded-fused", "tensor-fused", "projected")
                    and not compare and not parameters.get("emitFolded") and "reuse" not in parameters
                    and (choice not in ("tensor-fused", "projected") or method == "chart-fixed")
                    and (choice != "projected" or projected_available(manifest)),
                    "select one compatible contraction for a full plan without comparison, export or reuse")
            args.extend(["--method", choice])
        if "patterns" in parameters:
            n = parameters["patterns"]
            require(type(n) is int and n > 0 and n & (n - 1) == 0 and n * 19680 < 2**32
                    and count == 64512, "invalid pattern arrangement")
            args.extend(["--patterns", str(n)])
        if "emitFolded" in parameters:
            require(type(parameters["emitFolded"]) is bool, "invalid emitFolded")
            if parameters["emitFolded"]:
                require(count == 64512, "export needs all orbit rows")
                args.append("--emit-folded")
        if "reuse" in parameters:
            require(not compare, "choose compare or reuse")
            report = declared_file(work, "evidence", parameters["reuse"], inputs[-1])
            args.extend(["--reuse", report])
        if compare or "reuse" in parameters:
            args.extend(["--comparator", str(ROOT / "bin/vm-performance")])
        return ("centers/qualify.py", args), None

    declared, selectors = eight_options(parameters)
    require(len(declared) == len(inputs), "wrong inputs for eight")
    material = ["--lib", str(ROOT / "lib/libeight.so"), "--state", str(run)]
    for key, item in zip(declared, inputs, strict=True):
        material += ["--" + key, declared_file(work, key, parameters[key], item)]
    audit = [*material, "--progress-file", str(work / "verify.progress")]
    if "workers" in parameters:
        audit.extend(["--workers", str(parameters["workers"])])
    return (("eight/replay.py", ["run", *material, *selectors]), ("eight/audit.py", audit))


DEFAULT_CHECKPOINTS = "grouped"


def eight_options(parameters):
    common = {"operation", "calculationPackage"}
    options = {"layout": str, "priority": int, "workers": int, "lanes": int, "schedule": str, "degree": int,
               "backend": str, "tail": str, "prefix": int, "pilotDivisor": int, "fraction": str,
               "traceSpan": int, "termSpan": int, "traceReuse": str, "checkpoints": str}
    parameters = {"checkpoints": DEFAULT_CHECKPOINTS, **parameters}
    require(parameters["checkpoints"] in ("files", "grouped"), "unknown checkpoint mode")
    declared = ["curves", "bad"] + (["fallback"] if "fallback" in parameters else [])
    require(set(declared) <= set(parameters) <= common | set(options) | set(declared),
            "wrong parameters for eight")
    args = []
    for key, kind in options.items():
        if key in parameters:
            value = parameters[key]
            require(type(value) is kind and (kind is int or re.fullmatch(r"[a-z0-9/]+", value)),
                    "invalid numerical selector")
            args.append("--" + re.sub("[A-Z]", lambda m: "-" + m[0].lower(), key) + "=" + str(value))
    return declared, args


def estimate(parameters, manifest=None):
    if parameters.get("operation") == "level90":
        require(parallel_batch(parameters, manifest), "estimate requires a parallel center batch")
        names, args = ("batch",), []
        program = "centers/center_capacity.py"
    else:
        require(parameters.get("operation") == "eight", "estimate expects eight or a parallel center batch")
        names, args = eight_options(parameters)
        program = "eight/replay.py"
        args.insert(0, "estimate")
    for name in names:
        require(isinstance(parameters[name], str) and not Path(parameters[name]).is_absolute(),
                "use a relative input file")
        file = private(Path.cwd() / parameters[name], leaf=True)
        args.extend(["--" + name, str(file)])
    command = ["/usr/bin/python3", "-I", "-B", "-c", BOOTSTRAP, str(ROOT / program), *args]
    result = subprocess.run(command, env=native_env(), stdout=subprocess.PIPE)
    require(result.returncode == 0, "cannot estimate these inputs")
    return json.loads(result.stdout)


def native_env():
    return {"PATH": str(ROOT / "bin") + ":/usr/bin:/bin",
            "LANG": "C.UTF-8", "LD_LIBRARY_PATH": str(ROOT / "lib")}


def basis(spec):
    return {"program": spec["sourceIdentity"], "parameters": spec["parameters"],
            "materials": [row["identity"] for row in spec["inputs"]]}


def checkpoint_members(spec):
    params = spec["parameters"]
    if params["operation"] == "eight" and params.get("checkpoints", DEFAULT_CHECKPOINTS) == "grouped":
        return GROUPED_EIGHT
    if params["operation"] == "level90" and "batch" in params:
        return PARALLEL_MEMBERS if params.get("parallelCenters") else BATCH_MEMBERS
    return MEMBERS[params["operation"]]


def archive(spec, output, run):
    # Keep the Host receipt small even for tens of thousands of blocks.
    pattern = checkpoint_members(spec)
    with output.open("xb") as raw:
        with tarfile.open(fileobj=raw, mode="w", format=tarfile.USTAR_FORMAT) as tar:
            for path in sorted(run.rglob("*")):
                relative = str(path.relative_to(run))
                if not pattern.fullmatch(relative):
                    continue
                private(path, leaf=True)
                info = tarfile.TarInfo(relative)
                info.size = path.stat().st_size
                with path.open("rb") as f:
                    tar.addfile(info, f)
        raw.flush()
        os.fsync(raw.fileno())
    sync(output.parent)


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


def restore(spec, run):
    checkpoint = checkpoint_source(spec)
    if checkpoint is None:
        return 0
    source, original, previous = checkpoint
    operation = spec["parameters"]["operation"]
    required = ("binding.json", "partial") if operation == "level90" else ("run.json", "blocks")
    pattern = checkpoint_members(spec)
    if pattern is not PARALLEL_MEMBERS:
        (run / required[1]).mkdir()
    with source.open("rb") as stream:
        require("sha256:" + hashlib.file_digest(stream, "sha256").hexdigest() == original["identity"],
                "checkpoint identity differs")
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r:") as package:
            for entry in package:
                require(pattern.fullmatch(entry.name) and entry.type == tarfile.REGTYPE
                        and entry.size >= 0 and not entry.sparse, "unexpected checkpoint item")
                if pattern is PARALLEL_MEMBERS and entry.name.startswith("part-"):
                    part = run / entry.name.split("/", 1)[0]
                    (part / "partial").mkdir(mode=0o700, parents=True, exist_ok=True)
                    if "/active/" in entry.name:
                        (part / "active/partial").mkdir(mode=0o700, parents=True, exist_ok=True)
                elif entry.name.startswith("active/"):
                    # Only the exact, regular members above can create this tree.
                    (run / "active/partial").mkdir(mode=0o700, parents=True, exist_ok=True)
                with package.extractfile(entry) as src, (run / entry.name).open("xb") as dst:
                    shutil.copyfileobj(src, dst)
        stream.seek(0)
        require("sha256:" + hashlib.file_digest(stream, "sha256").hexdigest() == original["identity"],
                "checkpoint changed during restore")
    require((run / required[0]).is_file(), "incomplete checkpoint")
    return previous.get("computed", previous["completed"])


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

    def update(self, path):
        if not path.exists():
            return
        raw = json.loads(path.read_bytes())
        # Recovery validates formerly committed blocks. It cannot count them again
        # as fresh throughput in this invocation.
        total, completed = raw["total"], raw["completed"]
        require(type(total) is int and type(completed) is int and
                0 <= completed <= total and total > 0, "invalid numerical progress")
        if completed < self.initial:
            return
        sample = dict(unit=raw["unit"], completed=completed, total=total)
        if sample != self.latest:
            self.latest = sample
            self.sample()

    def execute(self, invocation, work, source_progress=None):
        program, args = invocation
        executable = ROOT / program
        env = native_env()
        argv = ["/usr/bin/python3", "-I", "-B", "-c", BOOTSTRAP, str(executable), *args]
        self.sent = False
        with (work / (executable.stem + ".json")).open("xb") as log, (
                work / (executable.stem + ".stderr")).open("xb") as err:
            with subprocess.Popen(argv, cwd=work, env=env, stdin=subprocess.DEVNULL,
                                  stdout=log, stderr=err) as child:
                try:
                    while True:
                        if source_progress:
                            self.update(source_progress)
                        if self.stopping and not self.sent:
                            # A group interrupt may already have reached the numerical
                            # runner. Its handlers are idempotent and finish active blocks.
                            child.terminate()
                            self.sent = True
                        try:
                            code = child.wait(timeout=0.06)
                            break
                        except subprocess.TimeoutExpired:
                            pass
                except BaseException:
                    if child.poll() is None:
                        child.terminate()
                    raise
            if source_progress:
                self.update(source_progress)
        return code


def checked_report(files, expected):
    raw = files[0].read_bytes()
    report = json.loads(raw)
    expected[files[0]] = "sha256:" + hashlib.sha256(raw).hexdigest()
    expected[files[1]] = "sha256:" + report["binding_sha256"]
    return report


def receipt(spec, destination, row, files, code, *, expected=None, scope=None):
    params = spec["parameters"]
    if scope is None:
        require(params["operation"] in ("eight", "level90"), "missing mathematical scope")
        scope = (FIRST_DERIVATIVE if params["operation"] == "eight" else
                 FINITE_CENTER if "plan" in params or "batch" in params else CONTROL_CENTER)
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


def begin():
    os.umask(0o077)
    spec = json.loads(os.environ["RH_CALCULATION_STATE"])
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


def run(get_installation):
    spec, destination, monitor = begin()
    issue = "dependency_mismatch"
    work = None
    try:
        pin, manifest = get_installation()
        require(pin == spec["parameters"]["calculationPackage"], "calculation package changed")
        issue = "input_invalid"
        work = Path(tempfile.mkdtemp(dir=destination.parent, prefix="rh-calc-"))
        data = work / "state"
        data.mkdir()
        computation, audit = shapes(spec, work, data, manifest)
        monitor.sample()
        monitor.initial = restore(spec, data)
        issue = "check_failed"
        code = monitor.execute(computation, work, data / "progress.json")
        parallel = spec["parameters"].get("parallelCenters", False)
        if code == 78 and (audit or parallel):
            issue = "memory_estimate_exceeds_available"
        if code == 79 and parallel:
            # The Host's storage_full includes insufficient space for the
            # requested allocation. The detailed estimate stays in progress.json.
            issue = "storage_full"
        if code == 75 or (parallel and code in (78, 79) and monitor.latest["completed"] > monitor.initial):
            output = work / "checkpoint.tar"
            archive(spec, output, data)
            failure = "interrupted" if code == 75 else issue
            return receipt(spec, destination, monitor.sample(failure=failure), [output], 75)
        if code == 2:
            issue = "input_invalid"
        elif code == 71:
            issue = "out_of_memory"
        elif monitor.stopping and code in (-signal.SIGINT, -signal.SIGTERM):
            issue = "interrupted"
        require(code == 0, "calculation failed")
        require(monitor.latest["completed"] == monitor.latest["total"], "partial output")
        expected = {}
        if audit:
            files = [data / "result.json", data / "run.json", work / "audit.json"]
            # Index the exact state before advertising completion. If this
            # check is interrupted, a later invocation rechecks committed work.
            numerical = monitor.latest["completed"]
            monitor.initial = 0
            monitor.started = time.monotonic()
            monitor.latest = dict(unit="audited_curves", completed=0, total=len(json.loads(
                (data / "result.json").read_bytes())["results"]))
            monitor.sample()
            audited = monitor.execute(audit, work, work / "verify.progress")
            if monitor.stopping and audited != 0:
                output = work / "checkpoint.tar"
                archive(spec, output, data)
                saved = dict(monitor.sample(failure="interrupted"), computed=numerical)
                return receipt(spec, destination, saved, [output], 75)
            require(audited == 0, "independent check failed")
            result = json.loads(files[0].read_bytes())
            checked = json.loads(files[-1].read_bytes())
            require(checked["status"] == "checked" and result["status"] == "completed"
                    and checked["samePythonDriver"] and result["run"] == checked["run"]
                    and result["total"] == checked["blocks"],
                    "audit identity differs")
        elif "batch" in spec["parameters"]:
            files = [data / "report.json", data / "binding.json"]
            report = checked_report(files, expected)
            require(report["schema"] == "level90-sum.v1"
                    and report["jet_method"] == spec["parameters"].get("jetMethod", "literal")
                    and "sha256:" + report["batch_sha256"] == spec["inputs"][0]["identity"]
                    and report["centers"] == len(report["center_results"]) > 0
                    and ("parallel" in report) == parallel
                    and all(entry["index"] == i for i, entry in enumerate(report["center_results"]))
                    and monitor.latest["total"] == report["centers"] * 64513
                    and report["outer"]["denominator_bits"] == 879
                    and report["outer"]["error_denominator_bits"] == 192
                    and int(report["outer"]["error_numerator"]) >= 0, "batch coverage or enclosure differs")
        else:
            files = [data / "report.json", data / "binding.json", data / "center.request", data / "center.expected"]
            report = checked_report(files, expected)
            record, = report["cases"]
            expected[files[2]] = "sha256:" + record["input_sha256"]
            expected[files[3]] = "sha256:" + record["response_sha256"]
            p = spec["parameters"]
            require(report["profile"] == "jet" and report["generation"]["rows"] == p["samples"]
                    and report["generation"]["method"] == p.get("jetMethod", "literal")
                    and record["rows"] == p["samples"]
                    and ("comparison" in record) == p.get("compare", False)
                    and ("reuse" in record) == ("reuse" in p)
                    and ("folded_export" in record) == p.get("emitFolded", False), "center payload differs")
            if "plan" in p:
                patterns, records = plan_counts(work / "center.txt", spec["inputs"][0]["identity"])
                require(record["labels"] == "plan" and report["input_kind"] == "level-90-research-center"
                        and report["outer_kind"] == "research-plan"
                        and record["patterns"] == patterns and record["records"] == records
                        and "sha256:" + record["plan_sha256"] == spec["inputs"][0]["identity"],
                        "declared center differs from computed center")
                if "contraction" in p:
                    require(record["executed"]["method"] == p["contraction"]
                            and record["executed"]["trial"]["method"] == p["contraction"]
                            and record["nonzeros"] == 19680 * record["patterns"]
                            and record["outer"]["error_scope"]["charged_jet_occurrences"] == 19680 * record["records"],
                            "installed contraction coverage differs")
                    if p["contraction"] == "projected":
                        check_projection(files[2], files[3], records, record)
            else:
                require(record["patterns"] == p.get("patterns", 8) and record["records"] == p.get("patterns", 512)
                        and record["labels"] == ("distinct" if "patterns" in p else "repeated"),
                        "generated control differs")
            if "reuse" in p:
                require("sha256:" + record["reuse"]["report_sha256"] == spec["inputs"][-1]["identity"],
                        "comparison evidence changed")
            if record.get("folded_export", {}).get("eligible"):
                folded = record["folded_export"]
                alternate = [data / "center.folded.request", data / "center.folded.expected"]
                expected[alternate[0]] = "sha256:" + folded["input_sha256"]
                expected[alternate[1]] = expected[files[3]]
                files.extend(alternate)
        require(monitor.latest["completed"] == monitor.latest["total"], "incomplete check")
        return receipt(spec, destination, monitor.sample(), files, 0, expected=expected)
    except (OSError, ValueError, TypeError, KeyError, OverflowError, MemoryError, tarfile.TarError) as exc:
        if isinstance(exc, MemoryError) or getattr(exc, "errno", None) == errno.ENOMEM:
            issue = "out_of_memory"
        elif getattr(exc, "errno", None) == errno.ENOSPC:
            issue = "storage_full"
        elif isinstance(exc, OverflowError):
            issue = "arithmetic_overflow"
        try:
            monitor.sample(failure=issue)
        except OSError:
            pass
        print(json.dumps({"failureCode": issue, "detail": str(exc),
                          "work": str(work) if work else None}), file=sys.stderr)
        return 1
