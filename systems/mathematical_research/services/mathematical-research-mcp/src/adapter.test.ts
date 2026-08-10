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
  sanitizedPythonEnvironment,
  type KillTree,
  type SpawnLike,
} from "./adapter.js";

const ATTEMPT_ID = "rca-0123456789abcdef0123";

class FakeChild extends EventEmitter {
  readonly pid = 41231;
  readonly stdout = new PassThrough();
  killed = false;

  kill(): boolean {
    this.killed = true;
    return true;
  }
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

function authorityPayload(valid: boolean, scope = "all"): Record<string, unknown> {
  const findings = valid
    ? []
    : [{ severity: "ERROR", location: "SECRET_PATH", message: "SECRET_DETAIL" }];
  return {
    schema_version: "tool_result.v1",
    tool_id: "tool.validator.mathematical_research",
    status: valid ? "ok" : "error",
    verb: "validate",
    data: {
      scope,
      counts: {
        claims: 3,
        counterexamples: 2,
        dag_edges: 1,
        unknown_private_count: 99,
      },
      findings,
      state_path: "SECRET_PATH",
    },
    errors: valid ? [] : [{ code: "mathematical_research_state_invalid", message: "SECRET_DETAIL" }],
    summary: "SECRET_SUMMARY",
  };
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
    writeFile(root, "scripts/tools/validate_mathematical_research.py"),
    writeFile(root, "scripts/tools/rh_remote_research_verification.py"),
    writeFile(
      root,
      "systems/mathematical_research/projects/riemann_hypothesis/research_state.json",
      "{}\n",
    ),
    writeFile(
      root,
      "systems/mathematical_research/contracts/schemas/research_state.schema.json",
      "{}\n",
    ),
    writeFile(
      root,
      "docs/systems/mathematical_research/Operations/RH_Active_Research_Campaign.md",
    ),
    writeFile(
      root,
      "docs/systems/mathematical_research/Operations/Research_Protocol.md",
    ),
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

test("live current authority validation runs through the real fixed wrapper", async () => {
  const result = await new ChildProcessMathematicalResearchValidationClient().validateAuthority({
    scope: "all",
  });
  assert.equal(result.valid, true);
  assert.equal(result.scope, "all");
  assert.equal(result.error_count, 0);
  assert.equal(result.mathematical_effect, "none");
  assert.equal(result.may_change_proof_state, false);
  assert.ok((result.counts.claims ?? 0) > 0);
});

test("authority adapter uses fixed argv, no shell, ignored input and stderr, and sanitized env", async () => {
  const root = await makeRepo();
  try {
    let observed: { command: string; args: readonly string[]; options: Parameters<SpawnLike>[2] } | undefined;
    const spawnImpl: SpawnLike = (command, args, options) => {
      observed = { command, args, options };
      const child = new FakeChild();
      closeWith(child, authorityPayload(true, "state"), 0);
      return asSpawned(child);
    };
    const result = await new ChildProcessMathematicalResearchValidationClient({
      repoRoot: root,
      spawnImpl,
    }).validateAuthority({ scope: "state" });
    assert.equal(result.valid, true);
    assert.equal(observed?.command, "python");
    assert.deepEqual(observed?.args, [
      "-I",
      "-B",
      path.join(root, "scripts", "tools", "validate_mathematical_research.py"),
      "validate",
      "--root",
      root,
      "--scope",
      "state",
      "--format",
      "json",
    ]);
    assert.equal(observed?.options.cwd, root);
    assert.equal(observed?.options.shell, false);
    assert.deepEqual(observed?.options.stdio, ["ignore", "pipe", "ignore"]);
    assert.equal(observed?.options.env?.PYTHONDONTWRITEBYTECODE, "1");
    assert.equal(observed?.options.env?.SECRET_VALUE, undefined);
    assert.deepEqual(Object.keys(sanitizedPythonEnvironment()).sort(), Object.keys(observed?.options.env ?? {}).sort());
  } finally {
    await removeRepo(root);
  }
});

test("synthetic invalid authority is a minimized successful semantic result", async () => {
  const root = await makeRepo();
  try {
    const spawnImpl: SpawnLike = () => {
      const child = new FakeChild();
      closeWith(child, authorityPayload(false), 1);
      return asSpawned(child);
    };
    const result = await new ChildProcessMathematicalResearchValidationClient({
      repoRoot: root,
      spawnImpl,
    }).validateAuthority({ scope: "all" });
    assert.deepEqual(result, {
      valid: false,
      scope: "all",
      finding_count: 1,
      error_count: 1,
      counts: { claims: 3, counterexamples: 2, dag_edges: 1 },
      mathematical_effect: "none",
      may_change_proof_state: false,
    });
    assert.doesNotMatch(JSON.stringify(result), /SECRET|state_path|summary/i);
  } finally {
    await removeRepo(root);
  }
});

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
        repoRoot: root,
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
      new ChildProcessMathematicalResearchValidationClient({ repoRoot: root, spawnImpl })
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
      new ChildProcessMathematicalResearchValidationClient({ repoRoot: root, spawnImpl })
        .validateRemoteAttempt({ attempt_id: ATTEMPT_ID }),
      "invalid_evidence",
    );
    assert.equal(spawned, false);
  } finally {
    await removeRepo(root);
  }
});

test("symlinked fixed authority input is rejected before child spawn", async (context) => {
  const root = await makeRepo();
  const outside = await fs.mkdtemp(path.join(os.tmpdir(), "mathematical-research-mcp-outside-"));
  try {
    const statePath = path.join(
      root,
      "systems",
      "mathematical_research",
      "projects",
      "riemann_hypothesis",
      "research_state.json",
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
      new ChildProcessMathematicalResearchValidationClient({ repoRoot: root })
        .validateAuthority({ scope: "state" }),
      "input_unsafe",
    );
  } finally {
    await removeRepo(root);
    await removeRepo(outside);
  }
});

test("oversize fixed input is rejected before child spawn", async () => {
  const root = await makeRepo();
  try {
    await writeFile(
      root,
      "systems/mathematical_research/projects/riemann_hypothesis/research_state.json",
      "x".repeat(256),
    );
    let spawned = false;
    await expectErrorClass(
      new ChildProcessMathematicalResearchValidationClient({
        repoRoot: root,
        maxInputBytes: 128,
        spawnImpl: () => {
          spawned = true;
          return asSpawned(new FakeChild());
        },
      }).validateAuthority({ scope: "state" }),
      "input_unsafe",
    );
    assert.equal(spawned, false);
  } finally {
    await removeRepo(root);
  }
});

test("fixed input digest change during execution is rejected", async () => {
  const root = await makeRepo();
  try {
    const statePath = path.join(
      root,
      "systems",
      "mathematical_research",
      "projects",
      "riemann_hypothesis",
      "research_state.json",
    );
    const spawnImpl: SpawnLike = () => {
      const child = new FakeChild();
      setImmediate(() => {
        void fs.writeFile(statePath, "{\"changed\":true}\n", "utf8").then(() =>
          closeWith(child, authorityPayload(true, "state"), 0),
        );
      });
      return asSpawned(child);
    };
    await expectErrorClass(
      new ChildProcessMathematicalResearchValidationClient({ repoRoot: root, spawnImpl })
        .validateAuthority({ scope: "state" }),
      "input_changed",
    );
  } finally {
    await removeRepo(root);
  }
});

test("timeout awaits process-tree teardown before returning the fixed error", async () => {
  const root = await makeRepo();
  try {
    let cleanupComplete = false;
    let child: FakeChild | undefined;
    const killTree: KillTree = async (value) => {
      await new Promise<void>((resolve) => setTimeout(resolve, 20));
      cleanupComplete = true;
      value.kill("SIGKILL");
    };
    const spawnImpl: SpawnLike = () => {
      child = new FakeChild();
      return asSpawned(child);
    };
    await expectErrorClass(
      new ChildProcessMathematicalResearchValidationClient({
        repoRoot: root,
        spawnImpl,
        killTree,
        timeoutMs: 5,
      }).validateAuthority({ scope: "state" }),
      "child_timeout",
    );
    assert.equal(cleanupComplete, true);
    assert.equal(child?.killed, true);
  } finally {
    await removeRepo(root);
  }
});

test("stdout limit awaits process-tree teardown and never retains child output", async () => {
  const root = await makeRepo();
  try {
    let cleanupComplete = false;
    const killTree: KillTree = async (child) => {
      await new Promise<void>((resolve) => setTimeout(resolve, 5));
      cleanupComplete = true;
      child.kill("SIGKILL");
    };
    const spawnImpl: SpawnLike = () => {
      const child = new FakeChild();
      setImmediate(() => child.stdout.write(`SECRET_CHILD_STREAM_${"x".repeat(128)}`));
      return asSpawned(child);
    };
    await expectErrorClass(
      new ChildProcessMathematicalResearchValidationClient({
        repoRoot: root,
        spawnImpl,
        killTree,
        maxStdoutBytes: 32,
      }).validateAuthority({ scope: "state" }),
      "child_output_too_large",
    );
    assert.equal(cleanupComplete, true);
  } finally {
    await removeRepo(root);
  }
});

test("one in-flight call is enforced with fail-fast busy", async () => {
  const root = await makeRepo();
  try {
    let release: (() => void) | undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const spawnImpl: SpawnLike = () => {
      const child = new FakeChild();
      void gate.then(() => closeWith(child, authorityPayload(true, "state"), 0));
      return asSpawned(child);
    };
    const client = new ChildProcessMathematicalResearchValidationClient({ repoRoot: root, spawnImpl });
    const first = client.validateAuthority({ scope: "state" });
    await new Promise<void>((resolve) => setImmediate(resolve));
    await expectErrorClass(client.validateAuthority({ scope: "state" }), "busy");
    release?.();
    assert.equal((await first).valid, true);
  } finally {
    await removeRepo(root);
  }
});

test("malformed child JSON and impossible exit semantics fail with fixed classes", async () => {
  const root = await makeRepo();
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
      new ChildProcessMathematicalResearchValidationClient({ repoRoot: root, spawnImpl: malformedSpawn })
        .validateAuthority({ scope: "state" }),
      "child_contract_invalid",
    );

    const wrongExitSpawn: SpawnLike = () => {
      const child = new FakeChild();
      closeWith(child, authorityPayload(true, "state"), 1);
      return asSpawned(child);
    };
    await expectErrorClass(
      new ChildProcessMathematicalResearchValidationClient({ repoRoot: root, spawnImpl: wrongExitSpawn })
        .validateAuthority({ scope: "state" }),
      "child_exit_invalid",
    );
  } finally {
    await removeRepo(root);
  }
});
