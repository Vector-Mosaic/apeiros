import { createHash } from 'node:crypto'
import { promises as fs } from 'node:fs'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { isDeepStrictEqual as same } from 'node:util'
import { isNativeMissingPathStartupRefusal, NATIVE_STARTUP_REFUSAL_EXECUTABLE_SHA256 } from '../../../packages/codex-thread-core/dist/index.js'
import { missionPermissionProfileId, RELEASE_CODEX_CLI_RELATIVE_PATH } from './config.js'
import type { JsonObject } from './mission-bridge.js'
import { readBoundNativeRecord, type FailedCommandFamily } from './participant-stopped-family.js'
import type { ParticipantExecutionRecord } from './participant-state.js'

function check(condition: unknown, site: string): asserts condition {
  if (!condition) throw new Error('stopped_recovery_startup_' + site)
}
function object(value: unknown): JsonObject {
  check(value && typeof value === 'object' && !Array.isArray(value), 'object_missing')
  return value as JsonObject
}
function rows(value: unknown): JsonObject[] {
  check(Array.isArray(value), 'array_missing')
  return value.map(object)
}
function text(value: unknown): string {
  check(typeof value === 'string' && value.length > 0 && !value.includes('\0'), 'text_invalid')
  return value
}
const sha = (v: string) => createHash('sha256').update(v).digest('hex')
const positive = (v: unknown): v is number => typeof v === 'number' && Number.isSafeInteger(v) && v > 0
const bareSha = (v: unknown): v is string => typeof v === 'string' && /^[a-f0-9]{64}$/.test(v)

function sourceBindings(target: FailedCommandFamily, e: ParticipantExecutionRecord, before: JsonObject) {
  check(!Object.hasOwn(target,'process_id') && target.execution_id === e.executionId && target.native_thread_id === e.nativeThreadId
    && target.custody_id === e.nativeCustodyId && text(target.turn_id) && text(target.item_id), 'execution_changed')
  const all = rows(before.processes), pid = Number(object(before.unit).MainPID)
  const host = all.find(p=>p.pid === pid), bridge = all.filter(p=>p.bridge_binding && p.ppid === pid)
  check(host && positive(pid) && bridge.length === 1 && bridge[0]!.uid === host.uid, 'host_changed')
  const releaseRoot = text(host.cwd), release = path.basename(releaseRoot), mission = text(object(bridge[0]!.bridge_binding).mission_id)
  check(path.isAbsolute(releaseRoot) && path.normalize(releaseRoot) === releaseRoot
    && path.basename(path.dirname(releaseRoot)) === 'releases' && /^[a-f0-9]{40}$/.test(release), 'donor_changed')
  const range = target.canonical_item, holders = all.flatMap(proc=>rows(proc.canonical_fds)
    .filter(file=>file.path===range.path).map(file=>({proc,file})))
  check(holders.length===1 && path.isAbsolute(range.path) && path.basename(range.path).startsWith('rollout-')
    && range.path.endsWith('-'+target.native_thread_id+'.jsonl'), 'rollout_unbound')
  const {proc,file} = holders[0]!, runtime = object(proc.native_runtime)
  check(proc.workspace_root===e.workspaceRoot && same(e.request.environments,[{environmentId:'local',cwd:e.workspaceRoot}])
    && proc.uid===host.uid && proc.ppid===pid && positive(proc.pid) && positive(proc.start_ticks) && positive(proc.start_unix_ms)
    && proc.exe===path.join(releaseRoot,RELEASE_CODEX_CLI_RELATIVE_PATH) && proc.permission_profile_id===missionPermissionProfileId(mission,release)
    && runtime.sha256===NATIVE_STARTUP_REFUSAL_EXECUTABLE_SHA256 && runtime.version==='0.169.0'
    && runtime.approval_policy==='never' && runtime.environment==='local' && bareSha(runtime.receipt_sha256)
    && positive(file.device) && positive(file.inode) && positive(file.bytes), 'producer_unbound')
  const context = object(runtime.turn_context)
  check(Number.isSafeInteger(context.start_byte) && Number(context.start_byte)>=0 && positive(context.end_byte)
    && Number(context.start_byte)<context.end_byte && context.end_byte<=range.start_byte && bareSha(context.sha256),
    'turn_range_changed')
  const turnRange = {path:range.path,start_byte:Number(context.start_byte),end_byte:context.end_byte,sha256:context.sha256}
  return {releaseRoot, proc, file, runtime, turnRange, release}
}

function record(raw: unknown, range: FailedCommandFamily['canonical_item'], extent: unknown): JsonObject {
  const line = text(raw)
  check(Number.isSafeInteger(range.start_byte) && range.start_byte>=0 && range.end_byte>range.start_byte
    && Number.isSafeInteger(range.end_byte) && range.end_byte<=Number(extent) && line.endsWith('\n') && !line.slice(0,-1).includes('\n')
    && Buffer.byteLength(line)===range.end_byte-range.start_byte && sha(line)===range.sha256, 'record_changed')
  return object(JSON.parse(line))
}

function commandCwd(item: JsonObject, releaseRoot: string) {
  const uri=text(item.cwd), cwd=fileURLToPath(uri), rel=path.relative(releaseRoot,cwd)
  check(pathToFileURL(cwd).href===uri && path.normalize(cwd)===cwd && rel.length>0 && !path.isAbsolute(rel)
    && rel!=='..' && !rel.startsWith('..'+path.sep), 'working_directory_outside_donor')
  return {cwd, parts:rel.split(path.sep)}
}

export function verifyStoppedStartupOriginal(target: FailedCommandFamily, execution: ParticipantExecutionRecord,
  before: JsonObject, original: JsonObject): void {
  const {releaseRoot, release, proc, file, runtime, turnRange} = sourceBindings(target,execution,before)
  const event=record(original.canonical_line,target.canonical_item,file.bytes), body=object(event.payload), item=object(body.item)
  const turnEvent=record(original.turn_context_line,turnRange,file.bytes), turn=object(turnEvent.payload)
  const started=Date.parse(text(turnEvent.timestamp)), completed=Date.parse(text(event.timestamp)), censused=Date.parse(text(before.observed_at))
  check(turnEvent.type==='turn_context' && turn.turn_id===target.turn_id && turn.cwd===execution.workspaceRoot
    && turn.approval_policy==='never' && object(turn.active_permission_profile).id===proc.permission_profile_id
    && Number(proc.start_unix_ms)<=started && started<=completed && completed<=censused, 'turn_changed')
  check(event.type==='event_msg' && body.type==='item_completed' && body.thread_id===target.native_thread_id
    && body.turn_id===target.turn_id && body.started_at_ms===completed && body.completed_at_ms===completed
    && item.type==='CommandExecution' && item.id===target.item_id && item.source==='unified_exec_startup'
    && !Object.hasOwn(item,'process_id') && same(item.duration,{secs:0,nanos:0}) && Array.isArray(item.command)
    && item.command.length>0 && item.command.every(arg=>typeof arg==='string')
    && isNativeMissingPathStartupRefusal({type:'commandExecution', id:item.id, source:'unifiedExecStartup',processId:null,
      status:item.status,exitCode:item.exit_code,durationMs:0,aggregatedOutput:item.aggregated_output}), 'original_not_missing_path_refusal')
  const {cwd,parts}=commandCwd(item,releaseRoot), missing=text(original.first_missing_path)
  check(original.release_sha===release && original.release_root===releaseRoot && original.command_cwd===cwd
    && parts.some((_,i)=>path.join(releaseRoot,...parts.slice(0,i+1))===missing), 'working_directory_witness_changed')
  const receiptRaw=text(original.runtime_receipt_json), receipt=object(JSON.parse(receiptRaw)), native=object(object(receipt.binaries).codex)
  check(sha(receiptRaw)===runtime.receipt_sha256 && receipt.schema==='rh-native-codex-build.v1' && receipt.status==='passed'
    && receipt.build_passed===true && receipt.upstream_version===runtime.version && receipt.version_output==='codex-cli '+runtime.version
    && receipt.target==='x86_64-unknown-linux-gnu' && receipt.managed_patch_id==='rh-managed-participant-control-v1'
    && object(receipt.managed_regression).name==='managed_participant_control_and_custody'
    && native.sha256===runtime.sha256 && positive(native.size_bytes) && native.origin==='patched-source-build', 'runtime_receipt_changed')
}

export async function readStoppedStartupOriginal(target: FailedCommandFamily, execution: ParticipantExecutionRecord,
  before: JsonObject): Promise<JsonObject> {
  const {releaseRoot,release,proc,file,turnRange} = sourceBindings(target,execution,before)
  const [line,turnLine] = await Promise.all([readBoundNativeRecord(target.canonical_item,file),readBoundNativeRecord(turnRange,file)])
  const item=object(object(object(JSON.parse(line)).payload).item), {cwd,parts}=commandCwd(item,releaseRoot)
  const receiptPath=path.join(path.dirname(text(proc.exe)),'runtime-identity.json')
  for (const filename of [releaseRoot,receiptPath]) {
    const st=await fs.lstat(filename)
    check(await fs.realpath(filename)===filename && st.uid===0 && (st.mode&0o022)===0
      && (filename===releaseRoot ? st.isDirectory() : st.isFile() && st.nlink===1), 'donor_file_changed')
  }
  let dir=releaseRoot, missing: string | null=null
  for (const component of parts) {
    dir=path.join(dir,component)
    try {
      const st=await fs.lstat(dir)
      check(st.isDirectory() && !st.isSymbolicLink() && st.uid===0 && (st.mode&0o022)===0, 'working_directory_ambiguous')
    } catch (err) {
      if ((err as NodeJS.ErrnoException).code!=='ENOENT') throw err
      missing=dir
      break
    }
  }
  check(missing,'missing_directory_unestablished')
  const original={canonical_line:line,turn_context_line:turnLine,release_root:releaseRoot,release_sha:release,
    command_cwd:cwd,first_missing_path:missing,runtime_receipt_json:await fs.readFile(receiptPath,'utf8')}
  verifyStoppedStartupOriginal(target,execution,before,original)
  return original
}
