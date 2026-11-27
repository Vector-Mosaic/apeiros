import { createHash } from 'node:crypto'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { isDeepStrictEqual as same } from 'node:util'
import { calculationPlanDigest, type CalculationRecord, type CalculationDisposition } from './participant-calculations.js'
import type { ParticipantClosedNativeCustody } from './participant-state.js'

type Row = Record<string, unknown>
type FilePin = {path: string; size: number; identity: string}
function requireFact(ok: unknown, fact: string): asserts ok {
  if (!ok) throw new Error('calculation_retirement_' + fact)
}
function object(v: unknown): Row {
  requireFact(v !== null && typeof v === 'object' && !Array.isArray(v), 'object')
  return v as Row
}
function list(v: unknown): unknown[] { requireFact(Array.isArray(v), 'list'); return v }
function text(v: unknown): string { requireFact(typeof v === 'string' && v.length > 0, 'text'); return v }
function integer(v: unknown): number { requireFact(typeof v === 'number' && Number.isSafeInteger(v) && v >= 0,'integer'); return v }
function pin(v: unknown): FilePin {
  const r=object(v), name=text(r.path), identity=text(r.identity)
  requireFact(path.isAbsolute(name) && path.normalize(name) === name && /^sha256:[0-9a-f]{64}$/.test(identity),'file_pin')
  return {path:name,size:integer(r.size),identity}
}
function contents(v: unknown, workspace?: string) {
  const r=object(v), file=pin(r), body=text(r.content), bytes=Buffer.from(body)
  requireFact(!workspace || file.path.startsWith(workspace + '/'),'workspace')
  requireFact(bytes.length === file.size && file.identity === 'sha256:'+createHash('sha256').update(bytes).digest('hex'),'content_digest')
  return {file, data:object(JSON.parse(body))}
}
// A sealed selection addresses original JSON fields. It cannot evaluate expressions,
// resolve external references, or read properties supplied by a prototype.
function field(root: Row, selector: unknown): unknown {
  let current: unknown = root
  for (const element of list(selector)) {
    const row=object(current), key=text(element)
    requireFact(Object.hasOwn(row,key),'field_missing')
    current=row[key]
  }
  return current
}
function owns(files: Map<string,FilePin>, file: FilePin) {
  requireFact(same(files.get(file.path),file),'workload_file')
}

function terminal(v: unknown, record: CalculationRecord, custodyId: string, closures: readonly ParticipantClosedNativeCustody[]) {
  const r=object(v), {file,data}=contents(r), e=object(data.payload), item=object(e.item)
  const turn=text(r.turn_id), id=text(r.item_id), pid=text(r.process_id), thread=record.registeredBy.nativeThreadId
  const completed=integer(e.completed_at_ms), started=integer(e.started_at_ms)
  requireFact(file.path.endsWith('-'+thread+'.jsonl') && text(r.content).endsWith('\n')
    && integer(r.end_byte) === integer(r.start_byte)+file.size && r.thread_id === thread
    && data.type === 'event_msg' && e.type === 'item_completed' && e.thread_id === thread && e.turn_id === turn
    && item.type === 'CommandExecution' && item.id === id && item.process_id === pid && item.status === 'completed'
    && item.exit_code === 0 && r.exit_code === 0 && r.status === 'completed' && same(r.command,item.command)
    && fileURLToPath(text(item.cwd)) === r.cwd && started <= completed && Date.parse(text(r.completed_at)) === completed
    && (r.custody_id === undefined || r.custody_id === custodyId),'terminal_event')
  const members=closures.filter(c=>c.executionId === record.registeredBy.executionId && c.nativeThreadId === thread && c.custodyId === custodyId)
  const matches=members.flatMap(c=>c.commands.filter(cmd=>cmd.turnId === turn && cmd.itemId === id))
  requireFact(members.length === 1 && Date.parse(members[0]!.closedAt) >= completed && matches.length === 1
    && matches[0]!.processId === pid && matches[0]!.exitCode === 0 && matches[0]!.status === 'completed'
    && matches[0]!.descendantStatus === 'settled','native_custody')
  return {file,started,completed,turn,id,pid,cwd:text(r.cwd),argv:list(item.command),output:item.aggregated_output}
}

function zeroPoll(poll: unknown, target: Row, record: CalculationRecord) {
  const p=object(poll), r=object(p.result)
  requireFact(p.state === 'completed' && p.executionId === record.registeredBy.executionId && p.custodyId === target.custody_id
    && r.turnId === target.turn_id && r.itemId === target.item_id && r.processId === target.process_id
    && r.sourceCommandMatches === true && r.descendantStatus === 'settled' && r.exited === true && r.exitCode === 0
    && r.error === null && r.snapshotMode === 'current' && r.controlApplied === false,'original_zero_exit')
}

function workload(m: Row, end: unknown, record: CalculationRecord, closures: readonly ParticipantClosedNativeCustody[], original: boolean) {
  const read=(v: unknown)=>contents(v,record.workspaceRoot)
  const reg=read(m.registration).data as unknown as CalculationRecord, plan=reg.plan
  requireFact(reg.schemaVersion === record.schemaVersion && reg.missionId === record.missionId && same(reg.registeredBy,record.registeredBy)
    && reg.workspaceRoot === record.workspaceRoot && reg.target === null && reg.stop === null
    && reg.admission.state === 'supported' && reg.admission.planDigest === calculationPlanDigest(plan)
    && plan.calculationId === m.calculation_id && plan.runToken === m.run_token && plan.source.identity === m.source_identity,'registration')
  if (original) requireFact(same(reg.plan,record.plan) && same(reg.launchScope,record.launchScope) && same(reg.admission,record.admission)
    && reg.registrationOperationId === record.registrationOperationId && reg.createdAt === record.createdAt,'original_registration')
  const receipt=read(m.calculation_receipt), r=receipt.data, files=new Map<string,FilePin>()
  requireFact(receipt.file.path === plan.stateReceiptPath && r.schemaVersion === 'workstation_control.rh_calculation_state.v1'
    && r.calculationId === plan.calculationId && r.runToken === plan.runToken && r.sourceIdentity === plan.source.identity
    && r.exitCode === 0 && r.disposition === 'completed' && integer(r.revision) > 0 && same(r.parameters,plan.parameters)
    && same(r.inputs,plan.inputs) && same(r.resumedFrom,plan.resumeFrom ?? null) && same(r.resumedMaterials,plan.resumeMaterials ?? null),'workload_receipt')
  for (const x of list(r.files)) { const f=pin(x); requireFact(!files.has(f.path) && f.path.startsWith(record.workspaceRoot+'/'),'file_membership'); files.set(f.path,f) }
  const materialSource=read(original ? m.ledger : m.preflight)
  owns(files,materialSource.file)
  const target=read(m.target).data, p=read(m.poll).data, event=terminal(end,record,reg.launchScope.custodyId,closures)
  requireFact(target.execution_id === record.registeredBy.executionId && target.native_thread_id === record.registeredBy.nativeThreadId
    && p.native_thread_id === target.native_thread_id && target.custody_id === reg.launchScope.custodyId && target.turn_id === event.turn
    && target.item_id === event.id && target.process_id === event.pid && event.cwd === plan.cwd
    && event.argv.at(-1) === plan.command,'launch')
  zeroPoll(p,target,record)
  return {reg,target,event,files,materialSource}
}

/** Recognize a consumed, subsequently retired intermediate in a successful, historical run.
 * The caller seals the original bytes, verifies the stopped physical scope and supplies its custody.
 * This operation certifies neither current availability of the files nor any scientific conclusion. */
export function verifyPriorRetiredCalculation(record: CalculationRecord, outcome: CalculationDisposition, currentPauseId: string,
  material: unknown, closures: readonly ParticipantClosedNativeCustody[]): void {
  const m=object(material), owner=record.registeredBy
  requireFact(m.schema === 'workstation_control.rh_calculation_retirement_evidence.v1' && m.mission_id === record.missionId
    && m.execution_id === owner.executionId && m.native_thread_id === owner.nativeThreadId && currentPauseId.length > 0
    && !record.stop?.pauseOperationIds.includes(currentPauseId) && record.target && same(record.target,outcome.target)
    && outcome.state === 'pending' && outcome.disposition === 'unresolved' && outcome.receipt === null && outcome.files.length === 0
    && outcome.settlement?.source === 'original_native_command_owner' && outcome.settlement.descendantStatus === 'settled','stopped_original')
  const producer=workload({...m,ledger:m.producer_ledger,
    target:m.producer_target,poll:m.producer_poll}, m.producer_terminal,record,closures,true)
  const t=producer.target
  requireFact(same(record.target,{...owner,turnId:t.turn_id,itemId:t.item_id,processId:t.process_id}),'target')
  zeroPoll(outcome.nativeOutcome,t,record)
  const successor=workload(object(m.successor),m.successor_terminal,record,closures,false)
  const retired=terminal(m.retirement_terminal,record,successor.reg.launchScope.custodyId,closures)
  requireFact(producer.reg.plan.calculationId !== successor.reg.plan.calculationId && producer.reg.plan.runToken !== successor.reg.plan.runToken
    && new Set([producer.event.id,successor.event.id,retired.id]).size === 3
    && producer.event.completed <= successor.event.started && successor.event.completed <= retired.started
    && producer.event.file.path === successor.event.file.path && successor.event.file.path === retired.file.path
    && producer.event.cwd === successor.event.cwd && successor.event.cwd === retired.cwd,'chronology')
  const selection=object(m.selectors)
  const produced=object(field(producer.materialSource.data,selection.producer_ledger_outputs))
  const consumed=object(field(successor.materialSource.data,selection.successor_input_files))
  requireFact(field(successor.materialSource.data,selection.successor_prior_ledger) === producer.materialSource.file.identity,'consumer_frontier')
  const intent=contents(m.retirement_intent,record.workspaceRoot), receipt=contents(m.retirement_receipt,record.workspaceRoot)
  const intended=object(field(intent.data,selection.retirement_intent_files)), reported=object(field(receipt.data,selection.retirement_receipt_files))
  requireFact(intent.file.path !== receipt.file.path && same(intended,reported),'retirement_receipt')
  const rows=list(m.retired_files), keys=new Set<string>(), missingFiles=new Map<string,FilePin>()
  for (const entry of rows) {
    const row=object(entry), key=text(row.key), f=pin(row)
    requireFact(!keys.has(key) && !missingFiles.has(f.path) && Object.hasOwn(reported,key)
      && same(reported[key],{identity:f.identity,size:f.size}) && Object.hasOwn(produced,key) && Object.hasOwn(consumed,key)
      && same(produced[key],f) && same(consumed[key],f),'retired_file')
    owns(producer.files,f)
    keys.add(key); missingFiles.set(f.path,f)
  }
  const observedMissing=list(m.missing_receipt_files).map(pin)
  requireFact(observedMissing.length === keys.size && new Set(observedMissing.map(f=>f.path)).size === keys.size
    && observedMissing.every(f=>same(missingFiles.get(f.path),f)),'observed_missing_set')
  const missing=/^ENOENT: no such file or directory, (?:realpath|stat|open) '([^']+)'$/.exec(outcome.reason)
  const missingKnown = missing ? missingFiles.has(missing[1]!) : outcome.reason === 'calculation_workload_receipt_or_material_missing'
  requireFact(keys.size > 0 && Object.keys(reported).length === keys.size && missingKnown,'missing_material')
  requireFact(retired.cwd === selection.retirement_cwd && retired.id === selection.retirement_item_id
    && same(retired.argv,selection.retirement_argv) && typeof selection.retirement_stdout === 'string' && retired.output === selection.retirement_stdout,'retirement_command')
}
