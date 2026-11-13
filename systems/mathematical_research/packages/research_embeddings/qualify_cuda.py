"""Bounded numerical/retrieval comparison against retained RH CPU evidence.

Run the admitted fixture on RH staging. The fixed worker argv selects the
authorized host numerical service. This does not start services, own capacity,
modify a discovery index, re-run CPU inference or certify mathematical claims.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import selectors
import signal
import sqlite3
import subprocess
import time

import numpy as np

from .runtime import DIMENSIONS, MODEL_REVISION

CPU_RECIPE = "77e9a765f68a5eb57305f393e1287b98cbe20a7c6bdc2009a19a67b234aae313"
STOP = False


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text())


def save(path: Path, value):
    temporary = path.with_suffix(path.suffix + ".part")
    with temporary.open("w") as stream:
        json.dump(value, stream, ensure_ascii=False, allow_nan=False, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def distribution(values):
    values = np.asarray(values, dtype=np.float64)
    return {"n": len(values), "minimum": float(values.min()), "median": float(np.median(values)),
            "p95": float(np.quantile(values, .95)), "maximum": float(values.max()), "mean": float(values.mean())}


def normalize(matrix):
    matrix = np.asarray(matrix, dtype=np.float64)
    norms = np.linalg.norm(matrix, axis=1)
    if matrix.ndim != 2 or matrix.shape[1] != DIMENSIONS or not np.isfinite(matrix).all() or np.any(np.abs(norms - 1) > 1e-4):
        raise ValueError("Vector dimensions, finiteness or normalization invalid")
    return matrix / norms[:, None]


def load_cpu(evidence: Path):
    # SQLite read-only transaction sees one complete retained snapshot, including
    # its existing WAL. No copied database or loose file hash replaces that cut.
    connection = sqlite3.connect(f"file:{evidence / 'discovery.sqlite'}?mode=ro", uri=True)
    connection.execute("BEGIN")
    rows = []
    vectors = []
    for row in connection.execute(
        "SELECT p.id,p.record_id,p.passage_id,p.ordinal,p.text,p.text_sha256,p.representation,p.descriptor,s.source_id,v.vector,v.dimensions "
        "FROM passages p JOIN sources s ON s.record_id=p.record_id "
        "JOIN vectors v ON v.text_sha256=p.text_sha256 AND v.recipe_id=? ORDER BY p.id", (CPU_RECIPE,)
    ):
        ident, record, passage, ordinal, text, sha, representation, descriptor, source, vector, dimensions = row
        if digest(text.encode()) != sha or dimensions != DIMENSIONS or len(vector) != DIMENSIONS * 4:
            raise ValueError("Retained CPU input/vector identity failed")
        rows.append({"id": ident, "record_id": record, "passage_id": passage, "ordinal": ordinal,
                     "text": text, "text_sha256": sha, "representation": representation,
                     "descriptor": json.loads(descriptor), "source_id": source})
        vectors.append(np.frombuffer(vector, dtype="<f4").copy())
    index_id = connection.execute("SELECT value FROM meta WHERE key='index_id'").fetchone()[0]
    connection.close()
    if len(rows) != 89:
        raise ValueError("This fixture requires the retained 89-passage cohort")
    return rows, normalize(vectors), index_id


class Worker:
    def __init__(self, configuration, output, profiling):
        self.config = configuration
        self.output = output
        self.profiling = profiling
        argv = configuration["argv"]
        if not argv or not Path(argv[0]).is_absolute() or not Path(configuration["cwd"]).is_absolute():
            raise ValueError("Worker argv/cwd must be explicit absolute bindings")
        if configuration.get("dimensions", DIMENSIONS) != DIMENSIONS:
            raise ValueError("Qualification requires the pinned full vector dimensions")
        self.error_log = (output / "worker-stderr.log").open("ab")
        self.process = subprocess.Popen(argv, cwd=configuration["cwd"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=self.error_log, start_new_session=True)
        self.pending = bytearray()
        self.selector = selectors.DefaultSelector()
        self.selector.register(self.process.stdout, selectors.EVENT_READ)
        self.counter = 0

    def close(self):
        # The installed client/worker owns service and capacity release. Closing
        # this session cancels its uncommitted request; no unit control is here.
        try:
            try:
                self.process.stdin.close()
            except BrokenPipeError:
                pass
            if self.process.poll() is None:
                try:
                    self.process.terminate()
                except ProcessLookupError:
                    pass
            self.process.wait()
        finally:
            self.selector.close()
            self.error_log.close()

    def exchange(self, request):
        if STOP:
            raise InterruptedError("Qualification stopped at its current request")
        self.process.stdin.write(json.dumps(request, ensure_ascii=False).encode() + b"\n")
        self.process.stdin.flush()
        while b"\n" not in self.pending:
            if STOP:
                raise InterruptedError("Qualification stopped; completed results retained")
            if not self.selector.select(.2):
                if self.process.poll() is not None:
                    raise RuntimeError("Selected worker ended before response")
                continue
            chunk = os.read(self.process.stdout.fileno(), 65536)
            if not chunk:
                raise RuntimeError("Selected worker output ended")
            self.pending.extend(chunk)
        line, _, remaining = self.pending.partition(b"\n")
        self.pending = bytearray(remaining)
        result = json.loads(line)
        if result.get("id") != request.get("id"):
            raise ValueError("Worker response identity mismatch")
        if result.get("status") != "ok":
            # Do not echo unknown library messages/private data. Preserve only
            # the selected structured numerical failure for owner diagnosis.
            allowed = {k: v for k, v in result.get("error", {}).items()
                       if k in ("code", "phase", "token_counts", "padded_tokens", "retryable", "cuda_memory", "details")}
            save(self.output / "failure.json", {"request_id": request.get("id"), "error": allowed})
            raise RuntimeError("Selected worker rejected qualification request; see failure.json")
        if result.get("recipe_id") != self.config["recipe_id"] or result.get("dimensions") != DIMENSIONS:
            raise ValueError("Worker recipe or dimensions mismatch")
        return result

    def describe(self):
        result = self.exchange({"id": "qualification-describe", "operation": "describe"})
        if result.get("device") != "cuda" or result.get("model_revision") != MODEL_REVISION:
            raise ValueError("Worker did not select pinned Qwen CUDA")
        if bool(result.get("qualification_profile")) != self.profiling:
            raise ValueError("Worker profiling mode differs from this qualification phase")
        save(self.output / f"worker-description-{self.counter}.json", result)
        self.counter += 1

    def embed(self, label, kind, texts):
        request = {"id": label, "operation": "embed", "kind": kind, "texts": texts,
                   "recipe_id": self.config["recipe_id"], "dimensions": DIMENSIONS}
        request_sha = digest(json.dumps(request, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode())
        saved = self.output / "responses" / (request_sha + ".json")
        if saved.exists():
            envelope = read_json(saved)
            if envelope["request_sha256"] != request_sha:
                raise ValueError("Saved request identity mismatch")
            result = envelope["response"]
            envelope["reused_saved_response"] = True
        else:
            started = time.perf_counter()
            result = self.exchange(request)
            envelope = {"request_sha256": request_sha, "request_id": label,
                        "kind": kind, "text_sha256": [digest(t.encode()) for t in texts],
                        "transport_seconds": time.perf_counter() - started, "observed_at_unix_seconds": time.time(),
                        "reused_saved_response": False, "response": result}
            save(saved, envelope)
            with (self.output / "progress.jsonl").open("a") as stream:
                json.dump({"request_id": label, "items": len(texts), "transport_seconds": envelope["transport_seconds"],
                           "metrics": result.get("metrics"), "response_file": saved.name}, stream)
                stream.write("\n"); stream.flush(); os.fsync(stream.fileno())
            print(json.dumps({"completed": label, "items": len(texts), "seconds": round(envelope["transport_seconds"], 3)}), flush=True)
        if result.get("recipe_id") != self.config["recipe_id"] or result.get("truncated") != [False] * len(texts):
            raise ValueError("Saved or live numerical result lost its recipe/untruncated identity")
        vectors = normalize(result["vectors"])
        if len(vectors) != len(texts) or len(result["token_counts"]) != len(texts):
            raise ValueError("Numerical result count mismatch")
        profiled = "kernel_profile" in result.get("metrics", {})
        if profiled != self.profiling:
            raise ValueError("Profiled batches cannot be used as ordinary throughput")
        return vectors, envelope


def source_neighbors(rows, index):
    target = rows[index]
    return [r for r in rows if r["record_id"] == target["record_id"] and abs(r["ordinal"] - target["ordinal"]) <= 1]


def compare(rows, cpu, gpu, query_gpu, queries, evidence):
    archived = {row["query_id"]: row for row in (json.loads(line) for line in (evidence / "query-results.jsonl").read_text().splitlines())
                if row["request"]["matching"] == "description"}
    assessments = {row["query_id"]: row for row in read_json(evidence / "mathematical-retrieval-assessment.json")["assessments"]}
    by_location = {(row["record_id"], row["passage_id"]): i for i, row in enumerate(rows)}
    cosines = np.sum(cpu * gpu, axis=1)
    documents = [{"id": row["id"], "text_sha256": row["text_sha256"], "cpu_gpu_cosine": float(cosines[i])}
                 for i, row in enumerate(rows)]
    reports = []
    review = []
    for q_index, query in enumerate(queries):
        scores = gpu @ query_gpu[q_index]
        cpu_documents_scores = cpu @ query_gpu[q_index]
        order = np.argsort(-scores, kind="stable")
        rank = {int(index): i + 1 for i, index in enumerate(order)}
        old = archived[query["id"]]["response"]["items"]
        assessed = assessments[query["id"]]
        target = old[assessed["intended_target_rank"] - 1]
        target_index = by_location[(target["record_id"], target["passage"]["passage_id"])]
        old_comparisons = []
        for old_rank, item in enumerate(old, 1):
            index = by_location[(item["record_id"], item["passage"]["passage_id"])]
            old_score = next(basis["cosine_similarity"] for basis in item["match_basis"] if basis["channel"] == "description")
            old_comparisons.append({"id": rows[index]["id"], "cpu_rank": old_rank, "gpu_rank": rank[index],
                "archived_cpu_query_cpu_document_score": old_score,
                "gpu_query_cpu_document_score": float(cpu_documents_scores[index]),
                "gpu_query_gpu_document_score": float(scores[index]),
                "total_score_change": float(scores[index] - old_score),
                "document_only_score_change_for_gpu_query": float(scores[index] - cpu_documents_scores[index])})
        visible = {r["id"] for index in order[:4] for r in source_neighbors(rows, int(index))}
        reports.append({"query_id": query["id"], "exact_retained_target_id": rows[target_index]["id"],
            "exact_retained_target_rank": rank[target_index],
            "target_in_top4_or_exact_adjacent_context": rows[target_index]["id"] in visible,
            "archived_top10_comparison": old_comparisons,
            "gpu_top10": [{"id": rows[index]["id"], "score": float(scores[index]),
                           "gap_to_next": float(scores[index] - scores[order[position + 1]])}
                          for position, index in enumerate(order[:10])],
            "prior_substantive_assessment": assessed})
        review.append({"query": query, "retained_expected_passage": rows[target_index],
                       "gpu_top4_with_exact_neighbors": [{"rank": i + 1, "passage": rows[index],
                           "context": source_neighbors(rows, int(index))} for i, index in enumerate(order[:4])]})
    return {"document_cosine_distribution": distribution(cosines), "per_document": documents,
            "screening_cosine_below_0_99": [d for d in documents if d["cpu_gpu_cosine"] < .99],
            "queries": reports,
            "limits": ["No retained CPU query vectors exist; no CPU query inference was recomputed.",
                       "Archived CPU query comparison covers its retained top10 only; document vectors cover all89.",
                       "Same source-grounded hand-selected cohort; this does not establish full-corpus recall or proof.",
                       "Exact target/context reach is structural evidence; mathematical assessment still requires reading.",
                       "CPU/GPU and batch-shape numerical results are not expected to be bit-identical."]}, review


def sample_groups(args):
    groups = {}
    if args.dataset_samples:
        samples = read_json(args.dataset_samples)
        profile = {r["text_sha256"]: r for r in read_json(args.token_profile)["rows"]}
        for kind in ("theorem", "theorem_slogan"):
            choices = [(profile[digest(r["text"].encode())]["tokens_including_instruction"], r)
                       for r in samples["records"] if r["kind"] == kind]
            choices.sort(key=lambda item: (item[0], item[1]["row_id"]))
            for quantile, name in ((.5, "median"), (.95, "p95")):
                center = int(quantile * (len(choices) - 1))
                start = max(0, min(len(choices) - 32, center - 16))
                groups[f"{kind}-{name}"] = [{"text": row["text"], "record": {k: v for k, v in row.items() if k != "text"}, "tokens": count}
                                          for count, row in choices[start:start + 32]]
    if args.fragments:
        source = read_json(args.fragments)
        selected_ids = {str(case["theorem_id"]) for case in source["cases"]}
        groups["long-lossless-fragments"] = [{"text": passage["text"], "record": {"record_id": source["record_id"],
            "passage_id": passage["passage_id"], "location": passage["location"]}}
            for passage in source["source"]["passages"] if passage["representation"] == "theorem_statement"
            and str(passage["location"].get("theorem_id")) in selected_ids and passage["location"].get("fragment_count", 1) > 1]
        if not groups["long-lossless-fragments"]:
            raise ValueError("Selected retained long-fragment cases are missing")
        groups["long-lossless-fragments"].sort(key=lambda r: len(r["text"].encode()), reverse=True)
    return groups


def run(args):
    os.umask(0o077)
    output = args.output
    output.mkdir(parents=True, exist_ok=True)
    (output / "responses").mkdir(exist_ok=True)
    rows, cpu, index_id = load_cpu(args.cpu_evidence)
    queries = read_json(args.cpu_evidence / "queries.json")["queries"]
    config = read_json(args.worker_config)
    groups = sample_groups(args)
    binding = {"source_ref": args.source_ref, "cpu_index_id": index_id, "cpu_recipe_id": CPU_RECIPE,
               "gpu_recipe_id": config["recipe_id"], "mode": args.mode,
               "cpu_vector_matrix_sha256": digest(cpu.astype("<f8").tobytes()),
               "cohort_text_sha256": [row["text_sha256"] for row in rows],
               "queries_sha256": digest((args.cpu_evidence / "queries.json").read_bytes()),
               "query_results_sha256": digest((args.cpu_evidence / "query-results.jsonl").read_bytes()),
               "worker_config_sha256": digest(args.worker_config.read_bytes())}
    if (output / "binding.json").exists() and read_json(output / "binding.json") != binding:
        raise ValueError("Existing qualification output belongs to different inputs/source/worker")
    save(output / "binding.json", binding)
    worker = Worker(config, output, args.mode == "profile")
    try:
        worker.describe()
        if args.mode == "profile":
            short = sorted(rows, key=lambda r: len(r["text"].encode()))[:2]
            long = (groups.get("long-lossless-fragments") or sorted(rows, key=lambda r: len(r["text"].encode()), reverse=True))[:1]
            profiles = []
            for label, selected in (("short", short), ("long", long)):
                _, result = worker.embed(f"qualification-profile-{label}", "document", [r["text"] for r in selected])
                profile = result["response"]["metrics"]["kernel_profile"]
                if not profile["cuda_kernels"] or not profile["sdpa_operators"]:
                    raise ValueError("Actual CUDA kernels/SDPA operators were not observed")
                profiles.append({"shape_case": label, "text_sha256": [digest(r["text"].encode()) for r in selected],
                                 "token_counts": result["response"]["token_counts"], "profile": profile})
            save(output / "kernel-selection.json", profiles)
            return
        gpu = np.empty_like(cpu)
        order = sorted(range(len(rows)), key=lambda i: len(rows[i]["text"].encode()))
        for offset in range(0, len(order), args.batch_size):
            chosen = order[offset:offset + args.batch_size]
            vectors, _ = worker.embed(f"cohort-{offset}", "document", [rows[i]["text"] for i in chosen])
            gpu[chosen] = vectors
        query_gpu, _ = worker.embed("fixed-eight-queries", "query", [q["query"] for q in queries])
        report, review = compare(rows, cpu, gpu, query_gpu, queries, args.cpu_evidence)
        save(output / "numerical-retrieval-comparison.json", report)
        save(output / "retrieval-review.json", review)
        consistency = []
        for index in (order[0], order[len(order) // 2], order[-1]):
            vector, _ = worker.embed(f"single-{rows[index]['id']}", "document", [rows[index]["text"]])
            consistency.append({"id": rows[index]["id"], "single_batch_cosine": float(vector[0] @ gpu[index])})
        save(output / "batch-consistency.json", consistency)
        timings = []
        for group, records in groups.items():
            for size in args.benchmark_batch_sizes:
                if size > len(records):
                    continue
                selected = records[:size]
                _, result = worker.embed(f"throughput-{group}-{size}", "document", [r["text"] for r in selected])
                metrics = result["response"]["metrics"]
                timings.append({"group": group, "batch_size": size, "records": [r["record"] for r in selected],
                    "token_counts": result["response"]["token_counts"], "metrics": metrics,
                    "transport_seconds": result["transport_seconds"],
                    "observed_at_unix_seconds": result["observed_at_unix_seconds"],
                    "reused_saved_response": result["reused_saved_response"],
                    "useful_tokens_per_inference_second": metrics["input_tokens"] / metrics["inference_seconds"]})
                save(output / "throughput.json", timings)
        worker.describe()
    finally:
        worker.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("evaluate", "profile"), required=True)
    parser.add_argument("--cpu-evidence", type=Path, required=True)
    parser.add_argument("--worker-config", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source-ref", required=True)
    parser.add_argument("--batch-size", type=int, required=True, help="Selected experimental cohort batch size, not a service throughput ceiling")
    parser.add_argument("--benchmark-batch-sizes", type=lambda value: [int(x) for x in value.split(',')], required=True)
    parser.add_argument("--dataset-samples", type=Path)
    parser.add_argument("--token-profile", type=Path)
    parser.add_argument("--fragments", type=Path)
    args = parser.parse_args()
    if args.batch_size < 1 or not args.benchmark_batch_sizes or min(args.benchmark_batch_sizes) < 1 or bool(args.dataset_samples) != bool(args.token_profile):
        parser.error("Use positive experimental batch sizes and paired dataset/token sample inputs")
    def stop(_signal, _frame):
        global STOP
        STOP = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    run(args)


if __name__ == "__main__":
    main()
