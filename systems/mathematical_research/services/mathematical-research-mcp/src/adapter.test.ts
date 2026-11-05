import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import { promises as fs } from "node:fs";
import os from "node:os";
import path from "node:path";
import { PassThrough } from "node:stream";
import test from "node:test";
import {
  ChildProcessMathematicalResearchValidationClient,
  MathematicalResearchValidationError,
  installedAdapterOptions,
  type SpawnLike,
} from "./adapter.js";

const ATTEMPT_ID = "rca-0123456789abcdef0123";

function bindings(root: string) {
  return {repoRoot: root, collectedRoot: path.join(root, "artifacts/workstation_control/remote_compute/collected"), pythonExecutable: process.execPath};
}


class FakeChild extends EventEmitter {
  readonly pid = 41231;
  readonly stdout = new PassThrough();
}

function asSpawned(child: FakeChild): ReturnType<SpawnLike> {
  return child as unknown as ReturnType<SpawnLike>;
}

function closeWith(child: FakeChild, value: unknown, code: number): void {
  setImmediate(() => {
    child.stdout.end(JSON.stringify(value));
    setImmediate(() => child.emit("close", code, null));
  });
}

function remotePayload(
  outcome: "passed" | "failed" | "invalid",
): Record<string, unknown> {
  const valid = outcome !== "invalid";
  return {
    schema_version: "tool_result.v1",
    tool_id: "tool.mathematical_research.rh_remote_research_verification",
    status: outcome === "passed" ? "ok" : "error",
    verb: "validate",
    data: {
      attempt_id: ATTEMPT_ID,
      valid,
      verification_outcome: outcome,
      evidence_class: "software_and_finite_calculations_only",
      mathematical_effect: "none",
      may_promote_claim: false,
      may_change_proof_state: false,
      findings: [{ message: "SECRET_EVIDENCE_DETAIL" }],
    },
    errors:
      outcome === "invalid"
        ? [{ code: "invalid_evidence", message: "SECRET_EVIDENCE_DETAIL" }]
        : [],
  };
}

async function writeFile(root: string, relativePath: string, contents = "fixture\n"): Promise<void> {
  const target = path.join(root, ...relativePath.split("/"));
  await fs.mkdir(path.dirname(target), { recursive: true });
  await fs.writeFile(target, contents, "utf8");
}

async function makeRepo(options: { remote?: boolean } = {}): Promise<string> {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), "mathematical-research-mcp-"));
  await Promise.all([
    writeFile(root, "scripts/tools/rh_remote_research_verification.py"),
    writeFile(
      root,
      "systems/mathematical_research/contracts/rh_remote_research_verification_profile.v1.json",
      "{}\n",
    ),
  ]);
  if (options.remote) {
    await Promise.all([
      writeFile(
        root,
        `artifacts/workstation_control/remote_compute/collected/${ATTEMPT_ID}/receipt.json`,
        "{}\n",
      ),
      writeFile(
        root,
        `artifacts/workstation_control/remote_compute/collected/${ATTEMPT_ID}/collection-attestation.json`,
        "{}\n",
      ),
    ]);
  }
  return root;
}

async function removeRepo(root: string): Promise<void> {
  await fs.rm(root, { recursive: true, force: true, maxRetries: 3, retryDelay: 25 });
}

async function expectErrorClass(
  operation: Promise<unknown>,
  expected: string,
): Promise<void> {
  await assert.rejects(operation, (error: unknown) => {
    assert.ok(error instanceof MathematicalResearchValidationError);
    assert.equal(error.errorClass, expected);
    assert.doesNotMatch(error.message, /SECRET|rca-|\\|\//);
    return true;
  });
}

for (const outcome of ["passed", "failed"] as const) {
  test(`remote ${outcome} evidence is a successful proof-neutral projection`, async () => {
    const root = await makeRepo({ remote: true });
    try {
      let observedArgs: readonly string[] = [];
      const spawnImpl: SpawnLike = (_command, args) => {
        observedArgs = args;
        const child = new FakeChild();
        closeWith(child, remotePayload(outcome), outcome === "passed" ? 0 : 1);
        return asSpawned(child);
      };
      const result = await new ChildProcessMathematicalResearchValidationClient({
        ...bindings(root),
        spawnImpl,
      }).validateRemoteAttempt({ attempt_id: ATTEMPT_ID });
      assert.deepEqual(result, {
        attempt_id: ATTEMPT_ID,
        valid: true,
        verification_outcome: outcome,
        evidence_class: "software_and_finite_calculations_only",
        mathematical_effect: "none",
        may_promote_claim: false,
        may_change_proof_state: false,
      });
      assert.deepEqual(observedArgs, [
        "-I",
        "-B",
        path.join(root, "scripts", "tools", "rh_remote_research_verification.py"),
        "validate",
        "--root", root,
        "--collected-root", bindings(root).collectedRoot,
        "--attempt-id",
        ATTEMPT_ID,
        "--format",
        "json",
      ]);
      assert.doesNotMatch(JSON.stringify(result), /SECRET/);
    } finally {
      await removeRepo(root);
    }
  });
}

test("invalid remote assessment is a fixed invalid_evidence error", async () => {
  const root = await makeRepo({ remote: true });
  try {
    const spawnImpl: SpawnLike = () => {
      const child = new FakeChild();
      closeWith(child, remotePayload("invalid"), 1);
      return asSpawned(child);
    };
    await expectErrorClass(
      new ChildProcessMathematicalResearchValidationClient({ ...bindings(root), spawnImpl })
        .validateRemoteAttempt({ attempt_id: ATTEMPT_ID }),
      "invalid_evidence",
    );
  } finally {
    await removeRepo(root);
  }
});

test("missing remote evidence fails before child spawn as invalid_evidence", async () => {
  const root = await makeRepo();
  try {
    let spawned = false;
    const spawnImpl: SpawnLike = () => {
      spawned = true;
      return asSpawned(new FakeChild());
    };
    await expectErrorClass(
      new ChildProcessMathematicalResearchValidationClient({ ...bindings(root), spawnImpl })
        .validateRemoteAttempt({ attempt_id: ATTEMPT_ID }),
      "invalid_evidence",
    );
    assert.equal(spawned, false);
  } finally {
    await removeRepo(root);
  }
});

test("symlinked fixed remote input is rejected before child spawn", async (context) => {
  const root = await makeRepo({ remote: true });
  const outside = await fs.mkdtemp(path.join(os.tmpdir(), "mathematical-research-mcp-outside-"));
  try {
    const statePath = path.join(
      root,
      "artifacts",
      "workstation_control",
      "remote_compute",
      "collected",
      ATTEMPT_ID,
      "receipt.json",
    );
    const target = path.join(outside, "state.json");
    await fs.writeFile(target, "{}\n", "utf8");
    await fs.rm(statePath);
    try {
      await fs.symlink(target, statePath, "file");
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "EPERM") {
        context.skip("Host does not permit symlink creation.");
        return;
      }
      throw error;
    }
    await expectErrorClass(
      new ChildProcessMathematicalResearchValidationClient({ ...bindings(root) })
        .validateRemoteAttempt({ attempt_id: ATTEMPT_ID }),
      "invalid_evidence",
    );
  } finally {
    await removeRepo(root);
    await removeRepo(outside);
  }
});

test("large fixed input is hashed and validated without a repository ceiling", async () => {
  const root = await makeRepo({ remote: true });
  try {
    await writeFile(
      root,
      `artifacts/workstation_control/remote_compute/collected/${ATTEMPT_ID}/receipt.json`,
      "x".repeat(9 * 1024 * 1024),
    );
    const spawnImpl: SpawnLike = () => {
      const child = new FakeChild();
      closeWith(child, remotePayload("passed"), 0);
      return asSpawned(child);
    };
    const result = await new ChildProcessMathematicalResearchValidationClient({
      ...bindings(root),
      spawnImpl,
    }).validateRemoteAttempt({ attempt_id: ATTEMPT_ID });
    assert.equal(result.valid, true);
  } finally {
    await removeRepo(root);
  }
});

test("fixed input digest change during execution is rejected", async () => {
  const root = await makeRepo({ remote: true });
  try {
    const statePath = path.join(
      root,
      "artifacts",
      "workstation_control",
      "remote_compute",
      "collected",
      ATTEMPT_ID,
      "receipt.json",
    );
    const spawnImpl: SpawnLike = () => {
      const child = new FakeChild();
      setImmediate(() => {
        void fs.writeFile(statePath, "{\"changed\":true}\n", "utf8").then(() =>
          closeWith(child, remotePayload("passed"), 0),
        );
      });
      return asSpawned(child);
    };
    await expectErrorClass(
      new ChildProcessMathematicalResearchValidationClient({ ...bindings(root), spawnImpl })
        .validateRemoteAttempt({ attempt_id: ATTEMPT_ID }),
      "invalid_evidence",
    );
  } finally {
    await removeRepo(root);
  }
});

test("a slow child is allowed to reach its terminal result without a repository deadline", async () => {
  const root = await makeRepo({ remote: true });
  try {
    const spawnImpl: SpawnLike = () => {
      const child = new FakeChild();
      setTimeout(() => closeWith(child, remotePayload("passed"), 0), 30);
      return asSpawned(child);
    };
    const result = await new ChildProcessMathematicalResearchValidationClient({
      ...bindings(root),
      spawnImpl,
    }).validateRemoteAttempt({ attempt_id: ATTEMPT_ID });
    assert.equal(result.valid, true);
  } finally {
    await removeRepo(root);
  }
});

test("large valid child output is projected without a repository payload ceiling", async () => {
  const root = await makeRepo({ remote: true });
  try {
    const spawnImpl: SpawnLike = () => {
      const child = new FakeChild();
      const payload = remotePayload("passed");
      payload.unprojected_padding = "x".repeat(2 * 1024 * 1024);
      closeWith(child, payload, 0);
      return asSpawned(child);
    };
    const result = await new ChildProcessMathematicalResearchValidationClient({
      ...bindings(root),
      spawnImpl,
    }).validateRemoteAttempt({ attempt_id: ATTEMPT_ID });
    assert.equal(result.valid, true);
    assert.equal("unprojected_padding" in result, false);
  } finally {
    await removeRepo(root);
  }
});

test("concurrent read-only validations are not rejected by an adapter worker cap", async () => {
  const root = await makeRepo({ remote: true });
  try {
    let release: (() => void) | undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const spawnImpl: SpawnLike = () => {
      const child = new FakeChild();
      void gate.then(() => closeWith(child, remotePayload("passed"), 0));
      return asSpawned(child);
    };
    const client = new ChildProcessMathematicalResearchValidationClient({ ...bindings(root), spawnImpl });
    const first = client.validateRemoteAttempt({ attempt_id: ATTEMPT_ID });
    await new Promise<void>((resolve) => setImmediate(resolve));
    const second = client.validateRemoteAttempt({ attempt_id: ATTEMPT_ID });
    release?.();
    assert.equal((await first).valid, true);
    assert.equal((await second).valid, true);
  } finally {
    await removeRepo(root);
  }
});

test("malformed child JSON and impossible exit semantics fail with fixed classes", async () => {
  const root = await makeRepo({ remote: true });
  try {
    const malformedSpawn: SpawnLike = () => {
      const child = new FakeChild();
      setImmediate(() => {
        child.stdout.end("SECRET_NOT_JSON");
        setImmediate(() => child.emit("close", 0, null));
      });
      return asSpawned(child);
    };
    await expectErrorClass(
      new ChildProcessMathematicalResearchValidationClient({ ...bindings(root), spawnImpl: malformedSpawn })
        .validateRemoteAttempt({ attempt_id: ATTEMPT_ID }),
      "child_contract_invalid",
    );

    const wrongExitSpawn: SpawnLike = () => {
      const child = new FakeChild();
      closeWith(child, remotePayload("passed"), 1);
      return asSpawned(child);
    };
    await expectErrorClass(
      new ChildProcessMathematicalResearchValidationClient({ ...bindings(root), spawnImpl: wrongExitSpawn })
        .validateRemoteAttempt({ attempt_id: ATTEMPT_ID }),
      "child_exit_invalid",
    );
  } finally {
    await removeRepo(root);
  }
});


test("installed binding requires explicit absolute interpreter, source and evidence homes", async () => {
  await expectErrorClass(installedAdapterOptions({}), "input_unavailable");
  await expectErrorClass(installedAdapterOptions({MATHEMATICAL_RESEARCH_SOURCE_ROOT: ".",
    MATHEMATICAL_RESEARCH_COLLECTED_ROOT: os.tmpdir(), MATHEMATICAL_RESEARCH_PYTHON: process.execPath}), "input_unavailable");
});

test("explicit collected home is independent of prepared source and exact interpreter ignores PATH", async () => {
  const root = await makeRepo({remote: true});
  const collected = await fs.mkdtemp(path.join(os.tmpdir(), "math-collected-"));
  try {
    await fs.rename(path.join(bindings(root).collectedRoot, ATTEMPT_ID), path.join(collected, ATTEMPT_ID));
    const configured = await installedAdapterOptions({MATHEMATICAL_RESEARCH_SOURCE_ROOT: root,
      MATHEMATICAL_RESEARCH_COLLECTED_ROOT: collected, MATHEMATICAL_RESEARCH_PYTHON: process.execPath});
    const spawnImpl: SpawnLike = (command, args, options) => {
      assert.equal(command, process.execPath);
      assert.equal(options.cwd, configured.repoRoot);
      assert.equal(args[args.indexOf("--collected-root") + 1], configured.collectedRoot);
      assert.equal(args[args.indexOf("--root") + 1], configured.repoRoot);
      const child = new FakeChild();
      closeWith(child, remotePayload("passed"), 0);
      return asSpawned(child);
    };
    const result = await new ChildProcessMathematicalResearchValidationClient({...configured, spawnImpl})
      .validateRemoteAttempt({attempt_id: ATTEMPT_ID});
    assert.equal(result.valid, true);
  } finally {
    await removeRepo(root);
    await removeRepo(collected);
  }
});
