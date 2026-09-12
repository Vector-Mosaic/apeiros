import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { ModuleKind, ScriptTarget, transpileModule } from 'typescript'

import { PINNED_MODEL_CATALOG_RELATIVE_PATH, readMissionHostConfig } from './config.js'
import type { JsonObject } from './mission-bridge.js'
import { inspectMissionGoalLaunch, requireMissionHostSnapshot } from './mission-host.js'

const SOURCE_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../../../..')
const BASELINE_SHA = '0000000000000000000000000000000000000000'
const HOST_PACKAGE = 'systems/workstation_control/services/rh-mission-host'

function run(command: string, args: string[], input?: string): string {
  const result = spawnSync(command, args, { cwd: SOURCE_ROOT, input, encoding: 'utf8', windowsHide: true,
    maxBuffer: 32 * 1024 * 1024, env: { ...process.env, PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1' } })
  assert.equal(result.status, 0, result.stderr)
  return result.stdout
}

function fileDigests(root: string): Record<string, string> {
  const result: Record<string, string> = {}
  for (const name of fs.readdirSync(root, { recursive: true })) {
    const relative = String(name)
    const candidate = path.join(root, relative)
    if (fs.lstatSync(candidate).isFile()) result[relative] = createHash('sha256').update(fs.readFileSync(candidate)).digest('hex')
  }
  return result
}

test('real owner snapshot and generated projection pass the compiled stopped inspector without launch effects', {
  skip: process.platform !== 'win32' && process.getuid?.() !== 0
    ? 'Immutable fixture releases require root ownership, matching the production config gate.' : false,
}, async (context) => {
  const temporaryRoot = await fs.promises.realpath(await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-launch-inspection-')))
  const authoritySourceCommit = 'a'.repeat(40)
  const selectedSha = 'b'.repeat(40)
  const candidateSha = 'c'.repeat(40)
  const releaseRoot = path.join(temporaryRoot, candidateSha)
  const selectedRoot = path.join(temporaryRoot, selectedSha)
  const fixtureIdentities = { candidate_release_sha: candidateSha, selected_release_sha: selectedSha,
    canonical_authority_source_commit: authoritySourceCommit }
  const missionId = 'mission.example.rh.fixture6'
  const projectId = 'project.riemann_hypothesis'
  const workspaceRoot = path.join(temporaryRoot, 'mission')
  const runtimeDir = path.join(temporaryRoot, 'runtime')
  const codexHome = path.join(temporaryRoot, 'codex-home')
  const goalsRoot = path.join(temporaryRoot, 'goals')
  const pythonPath = run('python', ['-c', 'import sys; print(sys.executable)']).trim()
  try {
    for (const folder of [releaseRoot, selectedRoot, runtimeDir, codexHome, goalsRoot]) await fs.promises.mkdir(folder, { recursive: true })
    for (const packagePath of [HOST_PACKAGE, 'systems/workstation_control/packages/codex-thread-core',
      'systems/workstation_control/packages/codex-remote-core']) {
      await fs.promises.cp(path.join(SOURCE_ROOT, packagePath, 'dist'), path.join(releaseRoot, packagePath, 'dist'), { recursive: true })
      await fs.promises.copyFile(path.join(SOURCE_ROOT, packagePath, 'package.json'), path.join(releaseRoot, packagePath, 'package.json'))
    }
    for (const relative of [PINNED_MODEL_CATALOG_RELATIVE_PATH, 'systems/workstation_control/ops/rh_launch_context_inspection.mjs',
      'systems/mathematical_research/contracts/rh_autonomous_mission_seed.v1.json', 'scripts/tools/rh_mission.py']) {
      const destination = path.join(releaseRoot, relative)
      await fs.promises.mkdir(path.dirname(destination), { recursive: true })
      await fs.promises.copyFile(path.join(SOURCE_ROOT, relative), destination)
    }
    const code = [
      'import json, sys', 'from pathlib import Path', 'repo=Path(sys.argv[1])', 'workspace=Path(sys.argv[2])',
      "research=repo/'systems'/'mathematical_research'/'packages'/'research_core'",
      "sys.path[:0]=[str(research), str(research/'tests'), str(repo/'systems'/'workstation_control'/'packages')]",
      'from research_core.canonical_snapshot import CANONICAL_STATE_REPO_PATH, load_canonical_snapshot',
      'from research_core.mission_interface import MissionInterface',
      'from research_core.mission_operation_contract import project_mission_host_model_projection',
      'from research_core.research_model import deep_thaw',
      'from test_mission_interface_direct import _direct_genesis_fixture',
      'selected=Path(sys.argv[4]).resolve()',
      "project='project.riemann_hypothesis'; mission='mission.example.rh.fixture6'",
      'if not workspace.exists():',
      ' selected_state=selected/CANONICAL_STATE_REPO_PATH',
      ' selected_state.parent.mkdir(parents=True)',
      ' selected_state.write_bytes((repo/CANONICAL_STATE_REPO_PATH).read_bytes())',
      ' canonical=load_canonical_snapshot(selected, source_commit=sys.argv[3])',
      ' assert canonical.ok and canonical.value is not None',
      ' MissionInterface.initialize_from_owner(workspace, project_id=project, mission_id=mission, canonical_snapshot=canonical.value,',
      "  genesis_seed=_direct_genesis_fixture(project_id=project, mission_id=mission), owner_command_id='launch-inspection-fixture')",
      'owner=MissionInterface.open(workspace, project, mission, canonical_repo_root=selected)',
      "print(json.dumps({'host_snapshot':owner.host_snapshot(), 'explicit_reconstruction':deep_thaw(owner.reconstruct()), 'projection':deep_thaw(project_mission_host_model_projection())}, ensure_ascii=False))",
    ].join('\n')
    const source = JSON.parse(run(pythonPath, ['-B', '-c', code, SOURCE_ROOT, workspaceRoot, authoritySourceCommit, selectedRoot])) as {
      host_snapshot: Record<string, unknown>; explicit_reconstruction: Record<string, unknown>; projection: Record<string, unknown>
    }
    const authority = ((source.host_snapshot.current_state as Record<string, unknown>).canonical_authority as {
      source_commit: string; canonical_authority_digest: string; canonical_state_sha256: string
    })
    assert.equal(authority.source_commit, authoritySourceCommit)
    assert.equal(new Set([candidateSha, selectedSha, authority.source_commit]).size, 3)
    await fs.promises.writeFile(path.join(releaseRoot, '.vector-mosaic-rh-mission-model-projection.json'), JSON.stringify(source.projection))
    const configPaths = { repoRoot: releaseRoot, missionWorkspaceRoot: workspaceRoot, runtimeDir, codexHome, goalsRoot,
      lockPath: path.join(temporaryRoot, 'runtime.lock'), pythonPath, codexCliPath: process.execPath }
    const config = readMissionHostConfig(missionId, configPaths)
    assert.equal(config.releaseSha, candidateSha)
    const openA1WorkspaceRoot = path.join(temporaryRoot, 'mission-open-a1')
    const openA1Code = [
      'import json, sys', 'from pathlib import Path', 'repo=Path(sys.argv[1])', 'workspace=Path(sys.argv[2])',
      "research=repo/'systems'/'mathematical_research'/'packages'/'research_core'",
      "sys.path[:0]=[str(research), str(research/'tests')]",
      'from research_core.canonical_snapshot import CANONICAL_STATE_REPO_PATH, load_canonical_snapshot',
      'from research_core.mission_interface import MissionInterface',
      'from test_mission_interface_direct import _direct_genesis_fixture',
      'selected=Path(sys.argv[4]).resolve()',
      "project='project.riemann_hypothesis'; mission='mission.example.rh.fixture6'",
      'canonical=load_canonical_snapshot(selected, source_commit=sys.argv[3])',
      'assert canonical.ok and canonical.value is not None',
      "owner=MissionInterface.initialize_from_owner(workspace, project_id=project, mission_id=mission, canonical_snapshot=canonical.value, genesis_seed=_direct_genesis_fixture(project_id=project, mission_id=mission), owner_command_id='launch-inspection-open-a1-fixture')",
      "authorized=owner.authorize_executive_epoch_from_owner({'expected_cut':owner.host_snapshot()['authorization_cut']})",
      "assert authorized['state']=='authorized'",
      "epoch=authorized['executive_epoch_id']", "goal=workspace.parent/'goal-open-a1'", 'goal.mkdir()',
      "bound=owner.bind_executive_epoch_from_owner({'executiveEpochId':epoch,'rootThreadId':'goal-thread:launch-inspection-open-a1','workspaceRoot':str(goal.resolve())})",
      "assert bound['state']=='bound'",
      "request={'schema_version':'mathematical_research.mission_semantic_request.v1','operation':'record_candidate','input':{",
      " 'candidate_id':'candidate:candidate.launch-inspection-open-a1','proposal_kind':'proof_architecture',",
      " 'exact_statement':'Every nontrivial zero of the Riemann zeta function lies on the critical line.',",
      " 'mechanism':'A purported unconditional argument proves RH.',",
      " 'scope_and_reach':'complete proof of the Riemann Hypothesis',",
      " 'complete_target_claim':{'target':'riemann_hypothesis','disposition':'proof'},",
      " 'standing':{'status':'open','basis':'The purported proof requires adversarial review.'},",
      " 'non_inferences':['Do not infer that the purported proof has survived review.']}}",
      'result=owner.execute_semantic_operation(request, executive_epoch_id=epoch)',
      "assert result['status']=='completed' and result['result']['open_candidate_a1'] is not None",
      'print(json.dumps(owner.host_snapshot(), ensure_ascii=False))',
    ].join('\n')
    const openA1Source = JSON.parse(run(pythonPath, [
      '-B', '-c', openA1Code, SOURCE_ROOT, openA1WorkspaceRoot, authoritySourceCommit, selectedRoot,
    ])) as Record<string, unknown>
    const openA1Snapshot = requireMissionHostSnapshot(openA1Source, config)
    const privateOpenA1 = openA1Snapshot.current_state.open_candidate_a1 as Array<Record<string, unknown>>
    const orientedOpenA1 = openA1Snapshot.executive_orientation.proof_attention.open_candidate_a1 as Array<Record<string, unknown>>
    assert.equal(privateOpenA1.length, 1)
    assert.equal(orientedOpenA1.length, 1)
    assert.notDeepEqual(privateOpenA1[0], orientedOpenA1[0])
    const privateRef = privateOpenA1[0].candidate_ref as Record<string, unknown>
    const orientedRef = orientedOpenA1[0].candidate_ref as Record<string, unknown>
    assert.equal(orientedRef.id, `candidate:${String(privateRef.identity)}`)
    assert.equal(orientedRef.revision, privateRef.revision)
    assert.equal(orientedRef.payload_sha256, privateRef.payload_sha256)
    assert.equal(orientedOpenA1[0].retrieval_handle, privateOpenA1[0].retrieval_handle)
    const before = fileDigests(workspaceRoot)
    const releaseBefore = fileDigests(releaseRoot)
    const selectedBefore = fileDigests(selectedRoot)
    const input = { mission_id: missionId, candidate_release_sha: candidateSha, selected_release_sha: selectedSha,
      binding: { mission_id: missionId, release_sha: selectedSha, workspace_root: workspaceRoot, runtime_dir: runtimeDir },
      config_paths: configPaths, host_snapshot: source.host_snapshot, host_state: null }
    const emitted = JSON.parse(run(process.execPath, [path.join(releaseRoot, 'systems/workstation_control/ops/rh_launch_context_inspection.mjs')],
      JSON.stringify(input))) as ReturnType<typeof inspectMissionGoalLaunch> & { workspace_root: string }
    const direct = inspectMissionGoalLaunch(config, source.host_snapshot, emitted.workspace_root)
    assert.deepEqual(emitted.request, direct.request)
    assert.deepEqual(emitted.construction, direct.construction)
    assert.deepEqual(emitted.compatibility, direct.compatibility)
    assert.deepEqual(emitted.executive_orientation, source.host_snapshot.executive_orientation)
    const emittedContinuity = (emitted.executive_orientation as JsonObject).continuity as JsonObject
    assert.ok('mission_strategy_changes_since_checkpoint' in emittedContinuity)
    assert.ok(!('owner_changes_since_checkpoint' in emittedContinuity))
    assert.match(emitted.request.developerInstructions, /orient refreshes the current Executive orientation/)
    assert.match(emitted.request.developerInstructions, /not a capture or all-owner inventory/)
    assert.match(emitted.request.developerInstructions, /mission_strategy_changes_since_checkpoint compares only the Mission and Strategy roots/)
    assert.match(emitted.request.developerInstructions, /state=none says only those roots are unchanged and says nothing about other owner kinds/)
    assert.match(emitted.request.developerInstructions, /retrieve mode=captures with exact thread_ids filters and page_size\/cursor paging/)
    assert.match(emitted.request.developerInstructions, /retrieve mode=read for only the exact selected capture artifacts/)
    assert.match(emitted.request.developerInstructions, /Resolve only an exact host_continuity\.capture_recovery_required notice when one is present/)
    assert.match(emitted.request.developerInstructions, /historical failures and retained output remain available through deliberate retrieval/)
    assert.match(emitted.request.developerInstructions, /An ordinary Executive may write only continue/)
    assert.match(emitted.request.developerInstructions, /durably preserved work or authored a truthful Strategy continue direction/)
    assert.match(emitted.request.developerInstructions, /Do not create a new Strategy revision solely as a checkpoint formality/)
    assert.doesNotMatch(emitted.request.developerInstructions, /durably preserved work and authored a truthful Strategy continue direction/)
    assert.match(emitted.request.developerInstructions, /external coordinator may read retained status, diagnose the exact problem, report it, and propose a correction/)
    assert.match(emitted.request.developerInstructions, /no authority to repair, test, commit, push, install, deploy, start, stop, or resume anything/)
    assert.doesNotMatch(emitted.request.developerInstructions, /external coordinator monitors, repairs and tests locally/)
    assert.doesNotMatch(emitted.request.developerInstructions, /one intentional orient refresh can expose several capture descriptors|retained_unintegrated_outputs|failed_epochs_since_checkpoint/)
    const missionTool = emitted.request.dynamicTools!.find(({ name }) => name === 'rh_mission')!
    assert.deepEqual(missionTool.inputSchema, config.missionModelProjection.inputSchema)
    assert.match(missionTool.description, /orient refreshes the current Executive orientation/)
    assert.match(missionTool.description, /search, inventory, checkpoint, changes_since_checkpoint, hooks, captures, and proof_attention/)
    assert.match(missionTool.description, /read consumes an exact selected handle/)
    assert.deepEqual(emitted.request.dynamicTools!.map(({ name }) => name), [
      'rh_mission', 'rh_mission_history_grant', 'rh_mission_history', 'rh_mission_a1_review_grant',
      'rh_mission_a1_review', 'rh_mission_admission_open', 'rh_mission_admission_grant', 'rh_mission_admission',
      'rh_formal_attempt', 'rh_mission_page', 'rh_mission_history_page', 'rh_mission_a1_review_page', 'rh_mission_admission_page',
    ])
    const operationNames = ['orient', 'retrieve', 'record_context', 'interpret_material', 'record_candidate',
      'record_branch', 'synthesize', 'record_strategy', 'checkpoint']
    assert.deepEqual(Object.keys(config.missionModelProjection.operationGuides), operationNames)
    assert.deepEqual((missionTool.inputSchema.properties as { operation: { enum: string[] } }).operation.enum,
      ['usage', ...operationNames])
    const generatedGuides = JSON.stringify(config.missionModelProjection.operationGuides)
    const strategyGuide = config.missionModelProjection.operationGuides.record_strategy
    const strategyInput = strategyGuide.input_schema as Record<string, unknown>
    const strategyProperties = strategyInput.properties as Record<string, Record<string, unknown>>
    assert.deepEqual(strategyProperties.mission_continuation.enum, ['continue'])
    assert.doesNotMatch(JSON.stringify(strategyGuide), /"closeout"|"pause"/)
    assert.doesNotMatch(generatedGuides, /copied from orient|id from orient|from orient or retrieve search/)
    assert.match(generatedGuides, /successful owner-write result/)
    assert.match(generatedGuides, /bounded retrieve/)
    assert.match(generatedGuides, /failed_interval_or_late_output/)
    assert.match(generatedGuides, /Read the exact captured result selected for interpretation/)
    assert.equal(emitted.compatibility.status, 'compatible')
    assert.equal(emitted.compatibility.context_allowance.tokens, 258400)
    assert.equal(emitted.host_continuity.launch_mode, 'fresh_successor')
    assert.equal(fs.existsSync(emitted.workspace_root), false)
    assert.deepEqual(fs.readdirSync(goalsRoot), [])
    assert.deepEqual(fs.readdirSync(runtimeDir), [])
    assert.deepEqual(fileDigests(releaseRoot), releaseBefore)
    const after = JSON.parse(run(pythonPath, ['-B', '-c', code, SOURCE_ROOT, workspaceRoot, authoritySourceCommit, selectedRoot])) as typeof source
    assert.deepEqual(after.host_snapshot, source.host_snapshot)
    assert.deepEqual(fileDigests(workspaceRoot), before)
    assert.deepEqual(fileDigests(selectedRoot), selectedBefore)
    assert.equal((source.host_snapshot.current_state as Record<string, unknown>).latest_executive_epoch, null)

    // Retained historical source is used only inside this disposable comparison.
    // No baseline fallback is shipped in the production constructor or inspector.
    const historicalSource = spawnSync('git', ['show', `${BASELINE_SHA}:${HOST_PACKAGE}/src/mission-host.ts`],
      { cwd: SOURCE_ROOT, encoding: 'utf8', windowsHide: true, maxBuffer: 16 * 1024 * 1024 })
    if (historicalSource.status !== 0) {
      context.diagnostic('Local baseline comparison not available: retained Git source is absent; compiled owner/inspector parity and no-effect checks passed.')
      return
    }
    const baselineSource = historicalSource.stdout
    const baselineJs = transpileModule(baselineSource, { compilerOptions: { module: ModuleKind.ES2022, target: ScriptTarget.ES2022 } }).outputText
    const baselinePath = path.join(releaseRoot, HOST_PACKAGE, 'dist', 'baseline-comparison.mjs')
    await fs.promises.writeFile(baselinePath, baselineJs)
    const baseline = await import(pathToFileURL(baselinePath).href) as { inspectMissionGoalLaunch: (config: typeof configPaths,
      reconstruction: unknown, path: string) => { construction: { request_json: string }; request: { developerInstructions: string } } }
    const previous = baseline.inspectMissionGoalLaunch(config, source.explicit_reconstruction, emitted.workspace_root)
    const metrics = { scope: 'same_state_disposable_genesis_fixture', baseline_sha: BASELINE_SHA,
      baseline_request_utf8_bytes: Buffer.byteLength(previous.construction.request_json, 'utf8'),
      current_request_utf8_bytes: Buffer.byteLength(emitted.construction.request_json, 'utf8'),
      baseline_developer_instructions_utf8_bytes: Buffer.byteLength(previous.request.developerInstructions, 'utf8'),
      current_developer_instructions_utf8_bytes: Buffer.byteLength(emitted.request.developerInstructions, 'utf8'),
      production_fit_or_wire_equivalence_claimed: false }
    const fixtureInput = path.join(temporaryRoot, 'export-input.json')
    await fs.promises.writeFile(fixtureInput, JSON.stringify({ source, current: emitted, baseline: previous, fixture_identities: fixtureIdentities }))
    const exporter = [
      'import json, sys, hashlib, socket', 'from pathlib import Path',
      "sys.path.insert(0, str(Path(sys.argv[1])/'systems'/'workstation_control'/'packages'))",
      'from rh_mission_host_control.launch_context_inspection import preserve_launch_context, _json_bytes',
      'from rh_mission_host_control.launch_context_attribution import analyze_launch_context',
      'def forbid_network(*args, **kwargs): raise AssertionError("Local fixture exporter cannot use the network")',
      'socket.socket.connect=forbid_network',
      'data=json.loads(Path(sys.argv[3]).read_text(encoding="utf-8"))',
      'snapshot=data["source"]["host_snapshot"]; current_state=snapshot["current_state"]',
      'authority=current_state["canonical_authority"]',
      'identities=data["fixture_identities"]',
      'assert Path(data["current"]["config_paths"]["repoRoot"]).name==identities["candidate_release_sha"]',
      'provenance={"inspection_kind":"local_fixture_no_runtime", "mission_id":current_state["mission_id"],',
      ' "observed_project_commit":current_state["observed_project_commit"], "inspection_release_sha":"local_fixture_uncommitted_worktree",',
      ' "candidate_release_sha":identities["candidate_release_sha"], "selected_release_sha":identities["selected_release_sha"],',
      ' "canonical_byte_source_release_sha":identities["selected_release_sha"],',
      ' "canonical_authority_source_commit":authority["source_commit"], "canonical_authority_digest":authority["canonical_authority_digest"],',
      ' "canonical_state_sha256":authority["canonical_state_sha256"], "workspace_identity_allocated":False,',
      ' "epoch_id":None,"root_thread_id":None,"turn_id":None,',
      ' "current_state_sha256":hashlib.sha256(_json_bytes(current_state)).hexdigest()}',
      'current={**data["current"], "schema_version":"wc.rh_mission_launch_context.v3",',
      ' "source_current_state":current_state,"source_host_snapshot":snapshot,"provenance":provenance}',
      'controller={"scope":"local_fixture_only","git_clean_release_claimed":False,"runtime_control_exercised":False}',
      'saved=preserve_launch_context(Path(sys.argv[2]),current,controller)',
      'baseline={**data["baseline"],"model":current["model"],"schema_version":"wc.rh_mission_launch_context.v1"}',
      'old=analyze_launch_context(baseline); new=analyze_launch_context(current)',
      'print(json.dumps({"artifact_directory":saved["artifact_directory"], "tokenizer":new["tokenizer"],',
      ' "baseline_request_estimated_tokens":old["exact_request_json_metrics"]["estimated_tokens"],',
      ' "current_request_estimated_tokens":new["exact_request_json_metrics"]["estimated_tokens"],',
      ' "baseline_developer_instructions_estimated_tokens":old["request_fields"]["developerInstructions"]["metrics"]["estimated_tokens"],',
      ' "current_developer_instructions_estimated_tokens":new["request_fields"]["developerInstructions"]["metrics"]["estimated_tokens"]}))',
    ].join('\n')
    const analyzed = JSON.parse(run(pythonPath, ['-B', '-c', exporter, SOURCE_ROOT, temporaryRoot, fixtureInput])) as Record<string, unknown>
    const exportDirectory = String(analyzed.artifact_directory)
    assert.equal(fs.readFileSync(path.join(exportDirectory, 'request.json'), 'utf8'), emitted.construction.request_json)
    const manifest = JSON.parse(fs.readFileSync(path.join(exportDirectory, 'manifest.json'), 'utf8')) as {
      provenance: Record<string, unknown>; controller: Record<string, unknown>
    }
    assert.equal(manifest.provenance.candidate_release_sha, candidateSha)
    assert.equal(manifest.provenance.selected_release_sha, selectedSha)
    assert.equal(manifest.provenance.canonical_byte_source_release_sha, selectedSha)
    assert.equal(manifest.provenance.canonical_authority_source_commit, authoritySourceCommit)
    assert.equal(manifest.provenance.canonical_authority_digest, authority.canonical_authority_digest)
    assert.equal(manifest.provenance.canonical_state_sha256, authority.canonical_state_sha256)
    assert.equal(manifest.provenance.inspection_kind, 'local_fixture_no_runtime')
    assert.equal(manifest.controller.git_clean_release_claimed, false)
    const receipt = { ...metrics, ...analyzed, fixture_identities: fixtureIdentities,
      fixture_owner_unchanged: true, release_unchanged_during_inspection: true, selected_canonical_bytes_unchanged: true,
      no_epoch_thread_or_workspace_created: true }
    context.diagnostic(JSON.stringify(receipt))
  } finally {
    const resolved = await fs.promises.realpath(temporaryRoot)
    const tempParent = await fs.promises.realpath(os.tmpdir())
    assert.equal(path.dirname(resolved).toLowerCase(), tempParent.toLowerCase())
    assert.ok(path.basename(resolved).startsWith('rh-launch-inspection-'))
    await fs.promises.rm(resolved, { recursive: true, force: true })
  }
})
