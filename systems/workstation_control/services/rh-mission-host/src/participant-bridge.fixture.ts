import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { PINNED_MODEL, PINNED_REASONING_EFFORT } from './config.js'
import type { JsonObject } from './mission-bridge.js'
import { BSD_PROJECT_ID } from './scientific-project.js'

export const shellQuote = (text: string): string => `'${text.replaceAll("'", "'\\''")}'`

export function resolvePythonExecutable(ownerRoot: string): string {
  const completed = spawnSync(
    process.platform === 'linux' ? '/usr/bin/python3' : 'python',
    ['-c', 'import sys; print(sys.executable)'],
    { cwd: ownerRoot, encoding: 'utf8', windowsHide: true },
  )
  assert.equal(completed.status, 0, completed.stderr)
  const executable = completed.stdout.trim()
  assert.equal(path.isAbsolute(executable), true)
  return executable
}

export function initializeParticipantWorkspace(python: string, workspace: string, projectId: string, missionId: string, releaseSha: string, projectionPath: string,
  nativeRecovery: boolean, ownerRoot: string): JsonObject {
  const preamble = [
    'import json,sys', 'from pathlib import Path', 'repo=Path(sys.argv[1])',
    "research=repo/'systems'/'mathematical_research'/'packages'/'research_core'",
    "sys.path[:0]=[str(research),str(research/'tests'),str(repo/'systems'/'workstation_control'/'packages')]",
    'from research_core.canonical_snapshot import load_canonical_snapshot',
    'from research_core.mission_interface import MissionInterface',
    'from research_core.mission_operation_contract import project_mission_host_model_projection',
    'from research_core.research_model import deep_thaw',
    'from research_core.workspace_paths import WorkspacePaths,attest_current_principal',
    'from research_core.workspace_schema import IdentityKind,TypedWorkspaceId',
    'from research_core.workspace_store import WorkspaceStore',
  ]
  const initialize = [
    'workspace=Path(sys.argv[2])',
    'if sys.argv[8]=="native":',
    ' import unittest',
    ' from test_workspace_organization_store import organization_store_fixture',
    ' from research_core.native_store_profile import requires_runtime',
    ' harness=organization_store_fixture(unittest.TestCase(),quiesced=True,commissioning_parent=workspace.parent,commissioning_source_commit=sys.argv[5],commissioning_project_id=sys.argv[3])',
    ' store=harness.store',
    ' assert store.paths.root==workspace and harness.mission_id==sys.argv[4]',
    ' with store.snapshot_connection() as connection: assert requires_runtime(connection)',
    ' owner=MissionInterface.open(workspace,store.project_id,harness.mission_id,canonical_snapshot=harness.fixture.canonical_snapshot)',
    ' owner.admit_participant_runtime()',
    'else:',
    ' loaded=load_canonical_snapshot(repo,project_id=sys.argv[3],source_commit=sys.argv[5])',
    ' assert loaded.ok and loaded.value is not None, loaded.failure',
    ' if sys.argv[3]=="project.birch_swinnerton_dyer":',
    '  seed=json.loads((repo/"systems/mathematical_research/contracts/bsd_autonomous_mission_seed.v1.json").read_text())',
    ' else:',
    '  from test_mission_interface_direct import _direct_genesis_fixture',
    '  seed=_direct_genesis_fixture(project_id=sys.argv[3],mission_id=sys.argv[4])',
    ' owner=MissionInterface.initialize_from_owner(workspace,project_id=sys.argv[3],mission_id=sys.argv[4],canonical_snapshot=loaded.value,genesis_seed=seed,owner_command_id="participant-process.fixture.bootstrap")',
    ' store=WorkspaceStore.open(WorkspacePaths.from_root(owner.workspace_root),expected_project_id=owner.project_id)',
    'metadata=store.read_metadata()',
    'store.release_writer(store.reissue_writer_lease(attest_current_principal()),expected_project_commit=metadata["current_project_commit"],expected_root_digest=metadata["current_root_digest"],expected_canonical_authority_digest=metadata["canonical_authority_digest"])',
    'metadata=store.read_metadata()',
    'cut={key:metadata[key] for key in ("current_root_digest","transition_head_digest","canonical_authority_digest")}',
    'cut["project_commit"]=metadata["current_project_commit"]',
    'mission=store.get_head(TypedWorkspaceId(IdentityKind.MISSION,owner.mission_id))',
    'selection=json.loads(sys.argv[6])',
    'policy=mission.payload["execution_policy"]',
    'if any(policy.get(key,policy["reasoning_effort"])!=value for key,value in selection.items()):',
    ' transition=owner.transition_model_policy_from_owner(expected_mission_revision=mission.reference.revision,expected_mission_payload_sha256=mission.payload_digest,expected_canonical_authority_digest=cut["canonical_authority_digest"],expected_store_cut=cut,target_selection=selection)',
    ' assert transition["target_selection"]==selection and transition["writer_lifecycle"]=="quiesced",transition',
    'projection=Path(sys.argv[7])',
    'projection.write_text(json.dumps(deep_thaw(project_mission_host_model_projection(project_id=sys.argv[3]))),encoding="utf-8")',
    'projection.chmod(0o600)',
  ]
  // The installed BSD fixture uses the same sealed interpreter binding as
  // the bridge. A bare staging tree keeps its explicit offline test inputs.
  const installedBsd = projectId === BSD_PROJECT_ID && fs.existsSync(path.join(ownerRoot, '.vector-mosaic-rh-native-runtime.json'))
  const source = (installedBsd
    ? [...preamble, 'from research_core.release_native_runtime import release_native_environment',
      'with release_native_environment(repo):', ...initialize.map(line => ' ' + line)]
    : [...preamble, ...initialize]).join('\n')
  const selection = { model: PINNED_MODEL, reasoning_effort: PINNED_REASONING_EFFORT, helper_reasoning_effort: PINNED_REASONING_EFFORT }
  const done = spawnSync(python, ['-X', 'utf8', '-c', source, ownerRoot, workspace, projectId, missionId, releaseSha, JSON.stringify(selection), projectionPath, nativeRecovery ? 'native' : 'direct'], {
    cwd: ownerRoot, encoding: 'utf8', windowsHide: true,
    env: { ...process.env, PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1' },
  })
  assert.equal(done.status, 0, done.stderr)
  const projection: unknown = JSON.parse(fs.readFileSync(projectionPath, 'utf8'))
  assert.ok(projection !== null && typeof projection === 'object' && !Array.isArray(projection))
  return projection as JsonObject
}

export async function fixtureBridgePython(root: string, ownerRoot: string, python: string,
  barrier?: { entered: string; release: string }): Promise<string> {
  let pythonPath = python
  // The real Host intentionally clears the bridge environment. Uninstalled
  // staging tests need the same explicit native library and digest that Core
  // admitted during workspace setup. Installed products select their own
  // sealed release descriptor. Never inherit the rest of the build environment.
  const setup: string[] = []
  const library = process.env.RH_NATIVE_INDEX_LIBRARY, digest = process.env.RH_NATIVE_INDEX_SHA256
  if (library && digest && !fs.existsSync(path.join(ownerRoot, '.vector-mosaic-rh-native-runtime.json'))
      && !fs.existsSync(path.join(ownerRoot, '.vector-mosaic-rh-mission-release.json'))) {
    assert.ok(path.isAbsolute(library) && /^[a-f0-9]{64}$/.test(digest))
    setup.push('export RH_NATIVE_INDEX_LIBRARY=' + shellQuote(library), 'export RH_NATIVE_INDEX_SHA256=' + shellQuote(digest))
  }
  if (barrier) setup.push(': > ' + shellQuote(barrier.entered), 'while [ ! -f ' + shellQuote(barrier.release) + ' ]; do /bin/sleep 0.02; done')
  if (setup.length) {
    pythonPath = path.join(root, 'fixture-python')
    await fs.promises.writeFile(pythonPath, ['#!/bin/sh', ...setup, 'exec ' + shellQuote(python) + ' "$@"', ''].join('\n'), { mode: 0o700 })
  }
  return pythonPath
}
