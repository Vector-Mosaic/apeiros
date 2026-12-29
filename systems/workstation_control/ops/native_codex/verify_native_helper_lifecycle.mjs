#!/usr/bin/env node
/**
 * Actual-native, credentialless helper-family qualification. RH staging only.
 *
 * The selected binary talks exclusively to this loopback Responses fixture.
 * Run unprivileged with non-loopback network denied by the staging owner. The
 * supplied release catalog is copied byte-for-byte; no account or Mission is
 * opened. Each policy variant has a 120-second fixture deadline, not a research limit.
 * Every case runs with both root Ultra/helper Ultra and root Ultra/helper Max.
 * Those are synthetic fixture policies, not a deployed Mission selection.
 * The cold-recovery phase selects helper Max, including a retained Ultra-to-Max
 * helper transition; its result states that phase separately from the opening policy.
 * The JSON-RPC/SSE fixture uses the Host's existing Node transport boundary and
 * only built-in modules. It needs no install, transpilation or ambient package.
 *
 * The late-spawn case briefly delays creation of the new thread's writer
 * in this fixture home only. It must observe a native spawn already admitted,
 * establish the family hold before member materialization, release the writer
 * and observe that member join held. Missing any step fails qualification.
 */
import assert from 'node:assert/strict'
import { spawn, spawnSync } from 'node:child_process'
import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs'
import http from 'node:http'
import path from 'node:path'
import readline from 'node:readline'
import { setTimeout as delay } from 'node:timers/promises'

const NAME = 'native-helper-lifecycle'
const SCHEMA = 'workstation_control.native_helper_lifecycle_verification.v1'
const POLICY = 'parent_owned_family_custody_v1'
const CASES = Object.freeze([
  'child_inherits_before_first_inference',
  'held_family_blocks_child_inference',
  'held_family_blocks_child_tools',
  'late_spawn_joins_held_family',
  'child_has_distinct_custody',
  'child_command_and_code_mode_custody',
  'helper_interrupt_and_resume',
  'family_quiescence_census',
])
const PROVIDER = 'helper_offline_fixture'
const MARKERS = Object.freeze({
  root: 'NATIVE_HELPER_FIXTURE_ROOT',
  child: 'NATIVE_HELPER_FIXTURE_CHILD',
  grandchild: 'NATIVE_HELPER_FIXTURE_GRANDCHILD',
})
const RESUME = 'NATIVE_HELPER_FIXTURE_RESUME'
const COLD_RESUME = 'NATIVE_HELPER_FIXTURE_COLD_RESUME'
const PROBE = 'helper_fixture_probe'
const CELL_CALL = 'child-retained-code-mode'
let interrupted = null
let activeFixture = null

const hash = bytes => createHash('sha256').update(bytes).digest('hex')
const message = text => ({ type: 'message', id: randomUUID(), role: 'assistant',
  content: [{ type: 'output_text', text }] })
const functionCall = (callId, name, args) => ({ type: 'function_call', call_id: callId,
  name, arguments: JSON.stringify(args) })
const customCall = (callId, input) => ({ type: 'custom_tool_call', call_id: callId, name: 'exec', input })
const input = text => [{ type: 'text', text, text_elements: [] }]
const outputFor = (body, callId) => body.input?.find(item => item.call_id === callId
  && ['function_call_output', 'custom_tool_call_output'].includes(item.type))?.output

function offeredTools(body) {
  // Responses Lite puts the current advertisement in AdditionalTools input;
  // ordinary Responses puts it in tools. Neither is inferred from config.
  const specifications = [...(body.tools ?? []),
    ...(body.input ?? []).filter(item => item.type === 'additional_tools').flatMap(item => item.tools ?? [])]
  return specifications.flatMap(specification => specification.type === 'namespace'
    ? specification.tools.map(tool => ({ namespace: specification.name, ...tool }))
    : [{ namespace: null, ...specification }])
}

function validateScriptedArguments(schema, args, toolName) {
  assert.equal(schema?.type, 'object', `${toolName} is not advertised with object arguments`)
  assert.ok(schema.properties && typeof schema.properties === 'object', `${toolName} omitted argument properties`)
  for (const required of schema.required ?? []) {
    assert.ok(Object.hasOwn(args, required), `${toolName} scripted call omitted required argument ${required}`)
  }
  for (const [key, value] of Object.entries(args)) {
    const property = schema.properties[key]
    assert.ok(property, `${toolName} does not advertise scripted argument ${key}`)
    const types = Array.isArray(property.type) ? property.type : [property.type]
    const actual = value === null ? 'null' : Array.isArray(value) ? 'array' : typeof value
    assert.ok(types.includes(actual) || (Number.isInteger(value) && types.includes('integer')),
      `${toolName}.${key} scripted value does not match advertised type`)
    if (property.enum) assert.ok(property.enum.includes(value), `${toolName}.${key} is outside its advertised enum`)
  }
}

function freshJSON(file, value) {
  const descriptor = fs.openSync(file, 'wx', 0o600)
  try { fs.writeFileSync(descriptor, JSON.stringify(value, null, 2) + '\n'); fs.fsyncSync(descriptor) }
  finally { fs.closeSync(descriptor) }
  const directory = fs.openSync(path.dirname(file), 'r')
  try { fs.fsyncSync(directory) }
  finally { fs.closeSync(directory) }
}

class Mailbox {
  items = []
  watchers = new Set()
  failure = null
  push(item) { this.items.push(item); for (const notify of this.watchers) notify() }
  fail(error) { this.failure ??= error; for (const notify of this.watchers) notify() }
  async take(predicate, deadline) {
    for (;;) {
      const index = this.items.findIndex(predicate)
      if (index !== -1) return this.items.splice(index, 1)[0]
      if (this.failure) throw this.failure
      assert.ok(!interrupted, `fixture interrupted by ${interrupted}`)
      const remaining = deadline - Date.now()
      assert.ok(remaining > 0, 'native helper fixture deadline')
      await new Promise((resolve, reject) => {
        const wake = () => { clearTimeout(timer); this.watchers.delete(wake); resolve() }
        const timer = setTimeout(() => {
          this.watchers.delete(wake)
          reject(new Error('native helper fixture deadline'))
        }, remaining)
        this.watchers.add(wake)
      })
    }
  }
}

class RPC {
  sequence = 0
  mailbox = new Mailbox()
  stderr = ''
  ending = false
  writeFailure = null
  constructor(child, deadline) {
    this.child = child
    this.deadline = deadline
    this.lines = readline.createInterface({ input: child.stdout })
    this.lines.on('line', line => {
      try { this.mailbox.push(JSON.parse(line)) }
      catch { this.mailbox.fail(new Error('native stdout contained non-JSON data')) }
    })
    child.stderr.on('data', bytes => { this.stderr = (this.stderr + bytes.toString('utf8')).slice(-16_384) })
    child.stdin.on('error', error => { this.writeFailure = error; this.mailbox.fail(error) })
    child.on('error', error => this.mailbox.fail(error))
    child.on('exit', (code, signal) => {
      if (!this.ending) this.mailbox.fail(new Error(`native App Server exited: ${code ?? signal}`))
    })
  }
  send(value) {
    assert.ok(!this.child.stdin.destroyed && !this.child.stdin.writableEnded && this.child.stdin.writable,
      'native request pipe is closed')
    this.child.stdin.write(JSON.stringify({ jsonrpc: '2.0', ...value }) + '\n')
  }
  receive(predicate) { return this.mailbox.take(predicate, this.deadline) }
  async exchange(method, params) {
    const id = `helper-fixture-${++this.sequence}`
    this.send({ id, method, params })
    return this.receive(item => item.id === id)
  }
  async request(method, params) {
    const result = await this.exchange(method, params)
    assert.ok(!result.error, `${method} rejected: ${JSON.stringify(result.error)}`)
    assert.ok(Object.hasOwn(result, 'result'), `${method} omitted result`)
    return result.result
  }
  async rejected(method, params) {
    const result = await this.exchange(method, params)
    assert.ok(result.error && typeof result.error === 'object', `${method} unexpectedly accepted wrong authority/custody`)
    return result.error
  }
}

/** /proc stat contains no credentials. Retain exact start ticks before shutdown
 * so reparenting or PID reuse cannot make cleanup hit a different process. */
function processTable() {
  const rows = new Map()
  for (const name of fs.readdirSync('/proc')) {
    if (!/^\d+$/.test(name)) continue
    try {
      const stat = fs.readFileSync(`/proc/${name}/stat`, 'utf8')
      const fields = stat.slice(stat.lastIndexOf(')') + 2).split(' ')
      rows.set(Number(name), { pid: Number(name), parent: Number(fields[1]), state: fields[0], startTicks: fields[19] })
    } catch { /* A process can exit between directory and stat reads. */ }
  }
  return rows
}

class ProcessCustody {
  known = new Map()
  constructor(pid) {
    this.root = pid
    this.capture()
    this.timer = setInterval(() => this.capture(), 100)
  }
  capture() {
    const table = processTable()
    const root = table.get(this.root)
    if (root && !this.known.has(this.root)) this.known.set(this.root, root)
    let changed = true
    while (changed) {
      changed = false
      for (const row of table.values()) {
        const parent = this.known.get(row.parent)
        if (!this.known.has(row.pid) && parent && table.get(row.parent)?.startTicks === parent.startTicks) {
          this.known.set(row.pid, row)
          changed = true
        }
      }
    }
  }
  living() {
    this.capture()
    const current = processTable()
    return [...this.known.values()].filter(row => {
      const observed = current.get(row.pid)
      return observed && observed.startTicks === row.startTicks && observed.state !== 'Z'
    })
  }
  stop() { clearInterval(this.timer) }
}

class Fixture {
  requestMailbox = new Mailbox()
  pendingHTTP = new Set()
  requests = []
  observations = []
  counts = new Map()
  threads = new Map()
  scriptedCallIds = new Set()
  initialized = null
  closing = false
  constructor(binary, directory, catalogBytes, model, caseName, helperEffort, expectedVersion) {
    this.binary = binary
    this.expectedVersion = expectedVersion
    this.directory = directory
    this.catalogBytes = catalogBytes
    this.model = model
    this.caseName = caseName
    // Descendant settlement is witnessed by the existing local Linux namespace
    // supervisor. A full-access launch has no such receipt and cannot prove it.
    this.sandbox = caseName === 'child_command_and_code_mode_custody' ? 'workspace-write' : 'danger-full-access'
    this.helperEffort = helperEffort
    this.deadline = Date.now() + 120_000
    this.executionId = `fixture-execution-${randomUUID()}`
    for (const name of ['codex', 'workspace', 'profile', 'tmp']) {
      this[name] = path.join(directory, name)
      fs.mkdirSync(this[name], { mode: 0o700 })
    }
  }
  record(phase, value = {}) {
    const row = { phase, at: new Date().toISOString(), ...value }
    this.observations.push(row)
    fs.appendFileSync(path.join(this.directory, 'observations.jsonl'), JSON.stringify(row) + '\n', { mode: 0o600 })
  }
  async until(predicate, reason, interval = 10) {
    for (;;) {
      assert.ok(!interrupted, `fixture interrupted by ${interrupted}`)
      if (this.requestMailbox.failure) throw this.requestMailbox.failure
      const value = await predicate()
      if (value) return value
      assert.ok(Date.now() < this.deadline, reason)
      await delay(interval)
    }
  }
  async launch() {
    this.server = http.createServer((request, response) => {
      void this.http(request, response).catch(error => {
        this.requestMailbox.fail(error)
        this.rpc?.mailbox.fail(error)
        if (!response.headersSent) response.writeHead(500, { 'Content-Length': 0 })
        response.end()
      })
    })
    await new Promise((resolve, reject) => { this.server.once('error', reject); this.server.listen(0, '127.0.0.1', resolve) })
    this.catalog = path.join(this.directory, 'catalog.json')
    fs.writeFileSync(this.catalog, this.catalogBytes, { flag: 'wx', mode: 0o600 })
    const config = [
      `model = ${JSON.stringify(this.model.slug)}`,
      'model_reasoning_effort = "ultra"',
      `model_catalog_json = ${JSON.stringify(this.catalog)}`,
      `model_provider = ${JSON.stringify(PROVIDER)}`,
      'approval_policy = "never"', `sandbox_mode = ${JSON.stringify(this.sandbox)}`,
      'cli_auth_credentials_store = "file"', 'project_root_markers = []',
      'tool_output_token_limit = 9223372036854775807',
      '[features]', 'plugins = false', 'remote_plugin = false',
      '[agents]', 'max_threads = 9223372036854775807', 'max_depth = 2',
      `default_subagent_reasoning_effort = ${JSON.stringify(this.helperEffort)}`,
      '[apps._default]', 'enabled = false',
      '[shell_environment_policy]', 'inherit = "none"',
      'set = { PATH = "/usr/bin:/bin" }',
      `[model_providers.${PROVIDER}]`, 'name = "Offline native helper fixture"',
      `base_url = "http://127.0.0.1:${this.server.address().port}/v1"`,
      'wire_api = "responses"', 'requires_openai_auth = false', 'supports_websockets = false',
      'request_max_retries = 0', 'stream_max_retries = 0', '',
    ].join('\n')
    fs.writeFileSync(path.join(this.codex, 'config.toml'), config, { flag: 'wx', mode: 0o600 })
    this.processEnv = { CODEX_HOME: this.codex, HOME: this.profile, USERPROFILE: this.profile,
      TMPDIR: this.tmp, TMP: this.tmp, TEMP: this.tmp, PATH: '/usr/bin:/bin', USER: 'fixture',
      CODEX_RH_ROOT_REASONING_EFFORT: 'ultra', CODEX_RH_HELPER_REASONING_EFFORT: this.helperEffort }
    await this.startProcess()
    const dynamicTools = [{ type: 'function', name: PROBE, description: 'Synthetic fixture probe; no external effect.',
      inputSchema: { type: 'object', properties: {}, additionalProperties: false } }]
    if (this.caseName === 'child_command_and_code_mode_custody') {
      const names = ['action', 'execution_id', 'native_thread_id', 'custody_id', 'item_id', 'process_id']
      dynamicTools.push({ type: 'function', name: 'rh_mission_calculation',
        description: 'Select the exact original command for this isolated fixture.',
        inputSchema: { type: 'object', additionalProperties: false, required: [...names, 'plan'],
          properties: { ...Object.fromEntries(names.map(key => [key, { type: 'string' }])),
            plan: { type: 'object', properties: { interruptOwned: { type: 'boolean' } },
              required: ['interruptOwned'], additionalProperties: false } } } })
    }
    const started = await this.rpc.request('thread/start', {
      model: this.model.slug, modelProvider: PROVIDER, cwd: this.workspace,
      approvalPolicy: 'never', sandbox: this.sandbox, dynamicTools,
    })
    this.root = started.thread.id
    this.threads.set('root', this.root)
    const bound = await this.control(this.root, 'bind')
    assert.equal(bound.held, true)
    this.rootCustody = bound.custodyId
    assert.equal(bound.helpersCoverage, 'current_family_incarnation')
    assert.deepEqual(bound.helperMembers, [])
    await this.control(this.root, 'release')
    await this.rpc.request('turn/start', { threadId: this.root, input: input(MARKERS.root) })
  }
  async startProcess() {
    this.child = spawn(this.binary, ['app-server', '--stdio', '--strict-config'], {
      cwd: this.workspace, env: this.processEnv, stdio: ['pipe', 'pipe', 'pipe'], detached: false,
    })
    assert.ok(this.child.pid, 'native App Server did not materialize')
    this.processes = new ProcessCustody(this.child.pid)
    this.rpc = new RPC(this.child, this.deadline)
    this.initialized = await this.rpc.request('initialize', {
      clientInfo: { name: 'native_helper_lifecycle_fixture', version: '1' },
      capabilities: { experimentalApi: true },
    })
    assert.equal(this.initialized.userAgent?.split(' (')[0].split('/').at(-1), this.expectedVersion, 'wrong native version')
    assert.equal(this.initialized.rhNativeHelperPolicy, POLICY, 'actual binary lacks helper policy')
    assert.equal(this.initialized.rhUltraEffortPolicy, 'explicit_catalog_mapping_no_fallback_v1')
    assert.deepEqual(this.initialized.rhReasoningPolicy, { rootEffort: 'ultra', helperEffort: this.helperEffort })
    assert.equal(path.resolve(this.initialized.codexHome), this.codex)
    this.rpc.send({ method: 'initialized' })
  }
  async coldRestartHeld() {
    const oldRootCustody = this.rootCustody
    const oldHelperEffort = this.helperEffort
    const before = await this.control(this.root, 'hold')
    assert.equal(before.familyAdmittedTools, 0)
    assert.equal(before.familyActiveInference, 0)
    assert.equal(before.familyWaitingInference, 0)
    assert.equal(before.familyActiveOwnerOperations, 0)
    for (const member of [{ threadId: this.root, custodyId: oldRootCustody }, ...before.helperMembers]) {
      const local = await this.control(member.threadId)
      assert.deepEqual(local.unresolvedCodeModeExecutions, [])
      assert.deepEqual((await this.commands(member.threadId, member.custodyId)).commands, [])
    }
    const requestsBefore = this.requests.length
    this.rpc.ending = true
    this.child.stdin.end()
    await this.until(() => this.child.exitCode !== null || this.child.signalCode !== null,
      'first native incarnation did not close cleanly')
    assert.equal(this.child.exitCode, 0)
    assert.equal(this.child.signalCode, null)
    await this.until(() => this.processes.living().length === 0,
      'old native helper incarnation retained a live process')
    this.processes.stop()
    this.rpc.lines.close()
    this.rootCustody = null
    // This is a stopped fixture configuration transition. Preserve native
    // history and the exact catalog; a new custody token cannot rewrite either.
    this.coldHelperEffort = 'max'
    this.helperEffort = this.coldHelperEffort
    this.processEnv.CODEX_RH_HELPER_REASONING_EFFORT = this.coldHelperEffort
    const configPath = path.join(this.codex, 'config.toml')
    const oldLine = `default_subagent_reasoning_effort = ${JSON.stringify(oldHelperEffort)}`
    const config = fs.readFileSync(configPath, 'utf8')
    assert.equal(config.split(oldLine).length, 2, 'fixture helper default has no exact unique owner')
    const descriptor = fs.openSync(configPath, 'w', 0o600)
    try {
      fs.writeFileSync(descriptor, config.replace(oldLine,
        `default_subagent_reasoning_effort = ${JSON.stringify(this.coldHelperEffort)}`))
      fs.fsyncSync(descriptor)
    } finally { fs.closeSync(descriptor) }
    await this.startProcess()
    const resumed = await this.rpc.request('thread/resume', { threadId: this.root, cwd: this.workspace })
    assert.equal(resumed.thread.id, this.root)
    const bound = await this.control(this.root, 'bind')
    assert.equal(bound.held, true)
    assert.notEqual(bound.custodyId, oldRootCustody)
    this.rootCustody = bound.custodyId
    const recovered = await this.control(this.root, 'recover_helpers')
    assert.equal(recovered.held, true)
    assert.equal(recovered.familyActiveInference, 0)
    assert.equal(this.requests.length, requestsBefore, 'cold recovery activated inference before release')
    this.record('cold_family_reconstituted_held', { rootThreadId: this.root,
      oldHelperThreadIds: before.helperMembers.map(member => member.threadId),
      recoveredHelperThreadIds: recovered.helperMembers.map(member => member.threadId),
      oldCustodyNotReused: true, noInferenceDuringRecovery: true,
      rootEffort: 'ultra', previousHelperEffort: oldHelperEffort, coldHelperEffort: this.coldHelperEffort,
      scope: 'quiescent old custody; no claim about previously unresolved commands or cells' })
    return { before, recovered }
  }
  async http(request, response) {
    assert.equal(request.method, 'POST')
    assert.equal(request.url, '/v1/responses')
    assert.ok(!request.headers['content-encoding'] || request.headers['content-encoding'] === 'identity')
    const chunks = []
    let size = 0
    for await (const chunk of request) {
      size += chunk.length
      assert.ok(size <= 8_388_608, 'unexpected fixture request size')
      chunks.push(chunk)
    }
    const body = JSON.parse(Buffer.concat(chunks).toString('utf8'))
    for (const item of body.input ?? []) {
      if (this.scriptedCallIds.has(item.call_id)
          && ['function_call_output', 'custom_tool_call_output'].includes(item.type)) {
        const output = typeof item.output === 'string' ? item.output : JSON.stringify(item.output)
        assert.ok(!/unsupported (?:custom tool )?call\b/i.test(output ?? ''),
          `native rejected scripted call ${item.call_id}: ${(output ?? '').slice(0, 1000)}`)
      }
    }
    // These are actual pinned native transport metadata, not model-authored
    // content. A parent transcript can legitimately quote a child's task.
    const nativeThreadId = request.headers['thread-id']
    if (this.privateStoppedCall && nativeThreadId !== this.privateStoppedCall.threadId) {
      assert.ok(!JSON.stringify(body.input).includes(this.privateStoppedCall.marker),
        'another native participant received the helper’s private stopped-call notice')
    }
    assert.equal(typeof nativeThreadId, 'string', 'native request omitted exact thread header')
    assert.equal(body.client_metadata?.thread_id, nativeThreadId, 'native HTTP/body thread identities differ')
    assert.equal(body.client_metadata?.session_id, request.headers['session-id'])
    let actor = 'root'
    let nativeParentThreadId = null
    if (nativeThreadId !== this.root) {
      const family = await this.control(this.root)
      const member = family.helperMembers.find(item => item.threadId === nativeThreadId)
      assert.ok(member, 'child reached provider before entering its managed family')
      nativeParentThreadId = member.parentThreadId
      if (nativeParentThreadId === this.root) actor = 'child'
      else {
        const parent = family.helperMembers.find(item => item.threadId === nativeParentThreadId)
        assert.equal(parent?.parentThreadId, this.root, 'unexpected native helper lineage')
        actor = 'grandchild'
      }
      const known = this.threads.get(actor)
      assert.ok(!known || known === nativeThreadId, 'native helper identity changed or duplicated')
      this.threads.set(actor, nativeThreadId)
    }
    assert.equal(body.model, this.model.slug, 'native helper changed the selected model')
    const expectedWireEffort = actor === 'root' || this.helperEffort === 'ultra'
      ? this.model.multi_agent_reasoning_effort : this.helperEffort
    assert.equal(body.reasoning?.effort, expectedWireEffort, 'native helper changed actual wire reasoning effort')
    const sequence = (this.counts.get(actor) ?? 0) + 1
    this.counts.set(actor, sequence)
    assert.ok(sequence <= 12, 'unexpected model continuation count')
    const tools = offeredTools(body)
    const names = tools.map(tool => ({ namespace: tool.namespace, name: tool.name, type: tool.type }))
    const row = { actor, sequence, nativeThreadId, nativeParentThreadId,
      model: body.model, effort: body.reasoning.effort,
      offered_tool_count: names.length, offered_tools: names.slice(0, 128),
      offered_tools_truncated: names.length > 128, offered_tools_sha256: hash(JSON.stringify(names)),
      receivedAt: new Date().toISOString() }
    this.requests.push(row)
    const call = { ...row, body, tools, response, answered: false, closed: false }
    this.pendingHTTP.add(call)
    response.once('close', () => { call.closed = true; this.pendingHTTP.delete(call) })
    if (this.closing) { this.answer(call, message('Fixture closing')); return }
    if (actor === 'root' && this.captureReportProbe) {
      this.requestMailbox.push(call)
    } else if (actor === 'root' && this.caseName !== 'late_spawn_joins_held_family') {
      this.answerRoot(call)
    } else if (actor === 'root' && sequence > 1) {
      this.answerRoot(call)
    } else this.requestMailbox.push(call)
  }
  answerRoot(call) {
    const serialized = JSON.stringify(call.body.input)
    const cold = serialized.includes(COLD_RESUME)
    const resuming = cold || serialized.includes(RESUME)
    const callId = cold ? 'root-followup-cold' : 'root-followup'
    if (resuming && outputFor(call.body, callId) === undefined) {
      this.answer(call, functionCall(callId, 'followup_task', { target: 'child',
        message: `${MARKERS.child}\n${cold ? COLD_RESUME : RESUME}` }))
    } else if (!resuming && outputFor(call.body, 'root-spawn') === undefined) {
      this.answer(call, functionCall('root-spawn', 'spawn_agent', { task_name: 'child', message: MARKERS.child, fork_turns: 'none' }))
    } else this.answer(call, message('Root fixture step complete'))
  }
  answer(call, item) {
    assert.equal(call.answered, false, 'fixture attempted duplicate provider response')
    assert.equal(call.closed, false, 'fixture attempted to answer a closed request')
    if (['function_call', 'custom_tool_call'].includes(item.type)) {
      const type = item.type === 'function_call' ? 'function' : 'custom'
      const matches = call.tools.filter(tool => tool.name === item.name && tool.type === type)
      assert.equal(matches.length, 1,
        `scripted ${type} call ${item.name} must match exactly one advertised tool; offered: ${JSON.stringify(call.offered_tools)}`)
      const tool = matches[0]
      if (['spawn_agent', 'followup_task', 'send_message'].includes(item.name)) {
        assert.equal(tool.namespace, 'collaboration', 'actual native V2 collaboration namespace changed')
      }
      if (type === 'function') validateScriptedArguments(tool.parameters, JSON.parse(item.arguments), item.name)
      if (tool.namespace !== null) item = { ...item, namespace: tool.namespace }
      this.scriptedCallIds.add(item.call_id)
      const schema = type === 'function' ? tool.parameters : tool.format
      const schemaFile = path.join(this.directory, `offered-scripted-tool-${randomUUID()}.json`)
      freshJSON(schemaFile, { source: 'actual_native_request_tool_advertisement',
        actor: call.actor, sequence: call.sequence, namespace: tool.namespace,
        name: tool.name, type, schema })
      this.record('scripted_call_matches_advertised_tool', { actor: call.actor, sequence: call.sequence,
        callId: item.call_id, namespace: tool.namespace, name: tool.name, type,
        schemaFile, schemaSha256: hash(JSON.stringify(schema)),
        parameterNames: type === 'function' ? Object.keys(tool.parameters.properties) : undefined,
        required: type === 'function' ? tool.parameters.required ?? [] : undefined,
        additionalProperties: type === 'function' ? tool.parameters.additionalProperties : undefined })
    }
    call.answered = true
    const id = `helper-fixture-${call.actor}-${call.sequence}`
    const events = [
      { type: 'response.created', response: { id } },
      { type: 'response.output_item.done', item },
      { type: 'response.completed', response: { id, usage: { input_tokens: 0, input_tokens_details: null,
        output_tokens: 0, output_tokens_details: null, total_tokens: 0 } } },
    ]
    const payload = events.map(event => `event: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`).join('')
    call.response.writeHead(200, { 'Content-Type': 'text/event-stream', 'Content-Length': Buffer.byteLength(payload) })
    call.response.end(payload)
    this.pendingHTTP.delete(call)
  }
  next(actor, sequence = 1) { return this.requestMailbox.take(call => call.actor === actor && call.sequence === sequence, this.deadline) }
  async control(threadId, action = 'read', operands = {}) {
    const value = await this.rpc.request('thread/managed/control', { threadId, executionId: this.executionId, action, ...operands })
    assert.equal(value.executionId, this.executionId)
    assert.equal(typeof value.custodyId, 'string')
    assert.ok(value.custodyId.length > 0)
    assert.ok(!value.unsupportedReason, `native helper control unsupported: ${value.unsupportedReason}`)
    assert.equal(value.helpersCoverage, 'current_family_incarnation')
    assert.ok(Number.isSafeInteger(value.helperGeneration) && value.helperGeneration >= 0)
    assert.ok(Array.isArray(value.helperMembers))
    assert.ok(Array.isArray(value.admittedToolCalls) && value.admittedToolCalls.length === value.admittedTools)
    assert.ok(Array.isArray(value.unresolvedCodeModeExecutions))
    for (const field of ['familyAdmittedTools', 'familyActiveInference', 'familyWaitingInference', 'familyActiveOwnerOperations']) {
      assert.ok(Number.isSafeInteger(value[field]) && value[field] >= 0, `missing family counter ${field}`)
    }
    if (this.rootCustody && threadId === this.root) assert.equal(value.custodyId, this.rootCustody)
    return value
  }
  async member(parentThreadId, actor) {
    const found = await this.until(async () => {
      const snapshot = await this.control(this.root)
      const members = snapshot.helperMembers.filter(member => member.parentThreadId === parentThreadId)
      assert.ok(members.length <= 1, 'fixture native spawn duplicated a child')
      return members[0] ? { member: members[0], snapshot } : null
    }, 'native helper did not enter family census')
    assert.ok(found.member.threadId && found.member.custodyId)
    assert.notEqual(found.member.threadId, parentThreadId)
    const local = await this.control(found.member.threadId)
    assert.equal(local.custodyId, found.member.custodyId)
    assert.notEqual(local.custodyId, this.rootCustody)
    this.threads.set(actor, found.member.threadId)
    this.record('member_observed', { actor, threadId: found.member.threadId, parentThreadId,
      helperGeneration: found.snapshot.helperGeneration, held: local.held })
    return { ...found.member, local }
  }
  async completed(threadId, status = 'completed') {
    const event = await this.rpc.receive(item => item.method === 'turn/completed' && item.params?.threadId === threadId)
    assert.equal(event.params.turn.status, status, `native turn did not end as ${status}: ${JSON.stringify(event.params.turn)}`)
    return event.params.turn
  }
  async retainFinal(threadId, expectedText) {
    const event = await this.rpc.receive(item => item.method === 'item/completed'
      && item.params?.threadId === threadId && item.params?.item?.type === 'agentMessage'
      && item.params.item.text === expectedText)
    const retained = { source: 'actual_native_item_completed', threadId,
      turnId: event.params.turnId, item: event.params.item }
    assert.ok(typeof retained.turnId === 'string' && retained.turnId)
    const file = path.join(this.directory, `retained-helper-final-${randomUUID()}.json`)
    freshJSON(file, retained)
    this.record('helper_final_retained_before_retirement', { threadId,
      turnId: retained.turnId, itemId: retained.item.id, materialFile: file,
      materialSha256: hash(fs.readFileSync(file)) })
  }
  async retireHelper(member, expectedFinalText, operationId = randomUUID()) {
    await this.retainFinal(member.threadId, expectedFinalText)
    await this.control(this.root, 'hold')
    const local = await this.until(async () => {
      const current = await this.control(member.threadId)
      return current.helperRetirementEligible === true ? current : null
    }, 'helper context did not settle before retirement')
    assert.equal(local.custodyId, member.custodyId)
    assert.equal(local.held, true)
    assert.equal(local.activeInference, 0)
    assert.equal(local.admittedTools, 0)
    assert.equal(local.activeOwnerOperations, 0)
    assert.deepEqual(local.unresolvedCodeModeExecutions, [])
    assert.ok(Number.isSafeInteger(local.commandSequence) && local.commandSequence >= 0,
      'original helper custody omitted its final command sequence')
    assert.deepEqual((await this.commands(member.threadId, member.custodyId)).commands, [])
    const operands = { helperThreadId: member.threadId, expectedCustodyId: member.custodyId, operationId }
    freshJSON(path.join(this.directory, `helper-retirement-request-${operands.operationId}.json`), {
      threadId: this.root, executionId: this.executionId, action: 'retire_helper', ...operands,
    })
    const closed = await this.control(this.root, 'retire_helper', operands)
    assert.equal(closed.held, true)
    const receipt = closed.helperRetirement
    assert.ok(receipt, 'helper retirement omitted its original native receipt')
    const expected = { operationId: operands.operationId, threadId: member.threadId,
      parentThreadId: member.parentThreadId, custodyId: member.custodyId, closed: true, state: 'closed',
      finalCommandSequence: local.commandSequence }
    for (const [key, value] of Object.entries(expected)) assert.equal(receipt[key], value,
      `helper retirement changed ${key}`)
    const retiredMember = closed.helperMembers.find(item => item.threadId === member.threadId)
    assert.equal(retiredMember?.closed, true)
    assert.equal(retiredMember.retirementOperationId, operands.operationId)
    assert.equal(retiredMember.custodyId, member.custodyId)
    assert.equal(retiredMember.finalCommandSequence, local.commandSequence)
    freshJSON(path.join(this.directory, `helper-retirement-receipt-${operands.operationId}.json`), receipt)
    // Both replay and original-result read are rooted in the surviving owner.
    // Neither may depend on reopening the just-retired helper Session.
    const replay = await this.control(this.root, 'retire_helper', operands)
    assert.deepEqual(replay.helperRetirement, receipt)
    assert.equal(replay.held, true)
    assert.equal(replay.helperMembers.find(item => item.threadId === member.threadId)?.custodyId, member.custodyId)
    assert.equal(replay.helperMembers.find(item => item.threadId === member.threadId)?.closed, true)
    assert.equal(replay.helperMembers.find(item => item.threadId === member.threadId)?.finalCommandSequence,
      local.commandSequence)
    const recovered = await this.control(this.root, 'read_helper_retirement', operands)
    assert.equal(recovered.helperRetirementUnattempted, undefined)
    assert.deepEqual(recovered.helperRetirement, receipt)
    assert.equal(recovered.held, true)
    await this.rpc.rejected('thread/managed/control', { threadId: this.root,
      executionId: this.executionId, action: 'retire_helper', ...operands,
      expectedCustodyId: `${member.custodyId}-wrong` })
    this.helperRetirementVerified = true
    this.record('helper_retirement_confirmed', { ownerThreadId: this.root,
      rootCustodyUnchanged: true, receipt, originalOperationReplayed: true,
      originalOperationRead: true, wrongCustodyRejected: true })
    return { operands, receipt }
  }
  async activeTurn(threadId) {
    const read = await this.rpc.request('thread/read', { threadId, includeTurns: true })
    const turns = read.thread.turns ?? []
    const active = [...turns].reverse().find(turn => ['inProgress', 'in_progress'].includes(turn.status))
    assert.ok(active?.id, 'native helper has no exact active turn to interrupt')
    return active.id
  }
  async commands(threadId, custodyId) {
    const result = await this.rpc.request('thread/managed/commands', {
      threadId, executionId: this.executionId, custodyId, afterCommandSequence: 0, limit: 64,
    })
    assert.equal(result.executionId, this.executionId)
    assert.equal(result.custodyId, custodyId)
    assert.equal(result.hasMore, false, 'fixture unexpectedly requires command pagination')
    assert.ok(Array.isArray(result.commands))
    return result
  }
  async owner(method, operands) {
    const request = { executionId: this.executionId, ...operands }
    let result = await this.rpc.request(method, request)
    while (result.state === 'pending') {
      assert.ok(Date.now() < this.deadline, 'original native owner operation exceeded fixture deadline')
      await delay(20)
      // Native readOperation identifies the original effect only. Resending
      // command/cell selectors is rejected and is not outcome reconciliation.
      result = await this.rpc.request(method, { threadId: request.threadId,
        executionId: request.executionId, custodyId: request.custodyId,
        operationId: request.operationId, action: 'readOperation' })
    }
    assert.equal(result.executionId, this.executionId)
    assert.equal(result.custodyId, request.custodyId)
    assert.equal(result.operationId, request.operationId)
    assert.equal(result.state, 'completed', `original owner operation unresolved: ${JSON.stringify(result)}`)
    this.record('owner_operation_completed', { method, operationId: result.operationId,
      threadId: request.threadId, action: request.action, request, response: result })
    return result
  }
  async cleanup() {
    this.closing = true
    const errors = []
    let unclean = false
    if (this.rpc && this.child.exitCode === null && this.child.signalCode === null) {
      this.rpc.deadline = Date.now() + 10_000
      try { if (this.root) await this.control(this.root, 'hold') }
      catch (error) { errors.push(`cleanup hold: ${error.message}`) }
      // Drain only fixture requests already received. No new model work is launched.
      for (const call of this.pendingHTTP) {
        if (!call.closed && !call.answered) {
          try { this.answer(call, message('Fixture cleanup')) }
          catch (error) { errors.push(`cleanup provider response: ${error.message}`) }
        }
      }
      for (const threadId of new Set(this.threads.values())) {
        try {
          const read = await this.rpc.request('thread/read', { threadId, includeTurns: true })
          for (const turn of read.thread.turns ?? []) {
            if (['inProgress', 'in_progress'].includes(turn.status)) {
              const interruption = await this.rpc.exchange('turn/interrupt', { threadId, turnId: turn.id })
              if (interruption.error) {
                assert.ok(interruption.error.code === -32600
                  && interruption.error.message === 'no active turn to interrupt',
                `turn/interrupt rejected: ${JSON.stringify(interruption.error)}`)
                // Completion can win between the read and exact interruption.
                // Accept only a fresh terminal read of that original turn; an
                // unrelated error, missing turn or replacement active turn fails.
                const reconciled = await this.rpc.request('thread/read', { threadId, includeTurns: true })
                assert.equal(reconciled.thread.id, threadId)
                const original = reconciled.thread.turns?.find(item => item.id === turn.id)
                assert.ok(original && ['completed', 'failed', 'interrupted'].includes(original.status),
                  'cleanup interruption lost its original terminal turn')
                assert.ok(!reconciled.thread.turns.some(item => ['inProgress', 'in_progress'].includes(item.status)),
                  'cleanup interruption raced a replacement active turn')
                this.record('cleanup_original_turn_already_terminal', { threadId,
                  turnId: turn.id, status: original.status, interruptionError: interruption.error })
              } else {
                assert.ok(Object.hasOwn(interruption, 'result'), 'turn/interrupt omitted result')
              }
            }
          }
        } catch (error) { errors.push(`cleanup native turn: ${error.message}`) }
      }
      this.rpc.ending = true
      this.child.stdin.end()
      const until = Date.now() + 10_000
      while (this.child.exitCode === null && this.child.signalCode === null && Date.now() < until) await delay(25)
      if (this.child.exitCode === null && this.child.signalCode === null) {
        unclean = true
        errors.push('native App Server did not close cleanly on EOF')
      }
    }
    if (this.processes) {
      // Native child services can finish just after their App Server exits.
      // Give that normal shutdown a bounded opportunity before exact cleanup.
      const orderlyUntil = Date.now() + 3000
      while (this.processes.living().length && Date.now() < orderlyUntil) await delay(25)
      for (const signal of ['SIGTERM', 'SIGKILL']) {
        const live = this.processes.living()
        if (live.length) unclean = true
        for (const process of [...live].reverse()) {
          const current = processTable().get(process.pid)
          if (current?.startTicks === process.startTicks && current.state !== 'Z') {
            try { globalThis.process.kill(process.pid, signal) }
            catch (error) { if (error.code !== 'ESRCH') errors.push(`exact fixture process cleanup: ${error.message}`) }
          }
        }
        const until = Date.now() + 2000
        while (this.processes.living().length && Date.now() < until) await delay(25)
      }
      this.processes.stop()
    }
    const remaining = this.processes?.living() ?? []
    if (this.rpc?.writeFailure) errors.push(`native request pipe failed: ${this.rpc.writeFailure.message}`)
    if (this.child && (this.child.exitCode !== 0 || this.child.signalCode !== null)) {
      errors.push(`native App Server did not exit successfully: ${this.child.exitCode ?? this.child.signalCode}`)
    }
    this.server?.closeAllConnections()
    if (this.server?.listening) await new Promise(resolve => this.server.close(resolve))
    this.rpc?.lines.close()
    return { cleanup_complete: remaining.length === 0 && errors.length === 0,
      unclean_stop: unclean, cleanup_errors: errors, cleanup_remaining: remaining,
      native_exit_code: this.child?.exitCode ?? null, native_exit_signal: this.child?.signalCode ?? null }
  }
}

// Optional installed-binary regression. Pause the single warmed Code Mode
// child of THIS private fixture only. EOF, deadline and normal completion all
// release the same pidfd. No production code, timing knobs or external input.
const PAUSE_SIDECAR = String.raw`
import os, select, signal, sys, time
from pathlib import Path

def stopping(signum, _):
    raise SystemExit(128 + signum)
signal.signal(signal.SIGTERM, stopping)
signal.signal(signal.SIGINT, stopping)
app_pid = int(sys.argv[1])
app = Path('/proc') / str(app_pid)
binary = Path(sys.argv[2])
def check(value):
    if not value:
        raise RuntimeError('fixture identity or fault-injection ordering changed')
def fields(p):
    return (p/'stat').read_text().rsplit(')', 1)[1].split()
def owned():
    check(os.getuid() != 0 and int(fields(app)[1]) == os.getppid())
    check((app/'exe').samefile(binary) and (app/'cmdline').read_bytes().split(b'\0')[1:] ==
          [b'app-server', b'--stdio', b'--strict-config', b''])
    pids = set()
    for task in (app/'task').iterdir():
        try: pids.update((task/'children').read_text().split())
        except (FileNotFoundError, ProcessLookupError): pass
    candidates = []
    for pid in pids:
        p = Path('/proc') / pid
        try:
            state = fields(p)
            if (p.stat().st_uid == os.getuid() and int(state[1]) == app_pid and state[0] != 'Z'
                    and (p/'exe').samefile(binary.with_name('codex-code-mode-host'))
                    and (p/'cmdline').read_bytes().split(b'\0')[1:] == [b'--listen',b'grpc+stdio://',b'']):
                candidates.append((p, state[19]))
        except (FileNotFoundError, ProcessLookupError, PermissionError): pass
    check(len(candidates) == 1)
    return candidates[0]
target = owned()
p = target[0]
fd = os.pidfd_open(int(p.name))
try:
    check(owned() == target and fields(p)[0] not in ('T','t'))
    try:
        signal.pidfd_send_signal(fd, signal.SIGSTOP)
        deadline = time.monotonic()+3
        while fields(p)[0] != 'T':
            check(time.monotonic() < deadline)
            time.sleep(.002)
        check(owned() == target)
        print('held', flush=True)
        check(select.select([sys.stdin], [], [], 25)[0] and sys.stdin.readline().strip() == 'release')
    finally:
        signal.pidfd_send_signal(fd, signal.SIGCONT)
finally:
    os.close(fd)
`

async function interruptedAssignment(fixture, expectation) {
  const retained = expectation === 'assignment-retained'
  const { first, child } = await ordinaryChild(fixture)
  await fixture.completed(fixture.root)
  const warm = 'warm-' + randomUUID()
  fixture.answer(first, customCall(warm, 'text("assignment-ready")'))
  const next = await fixture.next('child', 2)
  assert.ok(JSON.stringify(outputFor(next.body, warm)).includes('assignment-ready'))
  const turnId = await fixture.activeTurn(child.threadId)
  const before = await fixture.control(child.threadId)
  assert.deepEqual(before.unresolvedCodeModeExecutions, [])
  assert.equal(before.commandSequence, 0)
  const marker = path.join(fixture.workspace, 'must-not-run')
  const nested = { cmd: 'printf X >> must-not-run', workdir: fixture.workspace, shell: '/bin/sh',
    login: false, tty: false, yield_time_ms: 1000, max_output_tokens: 128 }
  const body = '// @exec: {"yield_time_ms": 30000}\nawait tools.exec_command('
    + JSON.stringify(nested) + '); await new Promise(r => setTimeout(r,60000)); text("too_late")'
  const controller = spawn('/usr/bin/python3', ['-IB', '-c', PAUSE_SIDECAR,
    String(fixture.child.pid), fixture.binary], { cwd: fixture.workspace, env: fixture.processEnv,
      stdio: ['pipe', 'pipe', 'inherit'] })
  const lines = readline.createInterface({ input: controller.stdout })
  const done = new Promise(resolve => {
    controller.once('error', error => resolve(error.message))
    controller.once('close', (code, sig) => resolve(sig ?? code))
  })
  controller.stdin.on('error', () => {}) // A lost writer is also a nonzero controller exit.
  const held = new Promise(resolve => lines.once('line', resolve))
  try {
    assert.equal(await Promise.race([held, done]), 'held')
    fixture.answer(next, customCall(CELL_CALL, body))
    const pending = await fixture.until(async () => {
      const current = await fixture.control(child.threadId)
      const head = current.unresolvedCodeModeExecutions.find(c => c.callId === CELL_CALL)
      if (!head) return null
      assert.equal(head.turnId, turnId)
      assert.ok(head.cellId == null)
      assert.equal(current.familyAdmittedTools, 1)
      assert.equal(current.admittedToolCalls[0]?.callId, CELL_CALL)
      assert.equal(current.admittedToolCalls[0]?.handler, 'code_mode_execute')
      return head
    }, 'dispatch notice was not observed before assignment')
    await fixture.control(fixture.root, 'hold')
    await fixture.rpc.request('turn/interrupt', { threadId: child.threadId, turnId })
    await fixture.completed(child.threadId, 'interrupted')
    const state = await fixture.control(child.threadId)
    fixture.record('interrupted_before_assignment', { pending, turnId, familyAdmittedTools: state.familyAdmittedTools })
    assert.equal(state.custodyId, child.local.custodyId)
    assert.equal(state.held, true)
    assert.deepEqual(state.unresolvedCodeModeExecutions, [pending])
    assert.equal(state.familyAdmittedTools, retained ? 1 : 0)
  } finally {
    controller.stdin.end('release\n')
    const exit = await done
    lines.close()
    assert.equal(exit, 0, 'could not identify, delay and release the private fixture companion')
  }
  const original = await fixture.until(async () => {
    const state = await fixture.control(child.threadId)
    assert.equal(state.custodyId, child.local.custodyId)
    assert.equal(state.held, true)
    assert.equal(state.unresolvedCodeModeExecutions.length, 1)
    if (state.familyAdmittedTools || state.familyActiveInference) return null
    return state.unresolvedCodeModeExecutions[0]
  }, 'original starter did not settle')
  assert.equal(original.turnId, turnId)
  assert.equal(original.callId, CELL_CALL)
  const method = 'thread/managed/codeMode'
  const identity = { threadId: child.threadId, custodyId: child.local.custodyId }
  if (retained) {
    assert.ok(original.cellId)
    let terminal = false
    for (let i = 0; i < 2 && !terminal; i++) {
      const operationId = 'late-' + randomUUID()
      const selector = { ...identity, ...original, operationId }
      const captured = await fixture.owner(method, { ...selector, action: 'poll' })
      assert.deepEqual(await fixture.owner(method, { ...identity, operationId, action: 'readOperation' }), captured)
      const observation = captured.result
      assert.equal(observation.source, 'live')
      assert.equal(observation.callId, CELL_CALL)
      assert.equal(observation.turnId, turnId)
      assert.equal(observation.cellId, original.cellId)
      assert.equal(observation.acknowledged, false)
      terminal = observation.terminal
      assert.deepEqual(Object.keys(observation.runtimeResponse), [terminal ? 'Terminated' : 'Yielded'])
      assert.ok(!JSON.stringify(observation.runtimeResponse).includes('too_late'))
      assert.deepEqual((await fixture.control(child.threadId)).unresolvedCodeModeExecutions, [original])
      freshJSON(path.join(fixture.directory, operationId + '.json'), captured)
      const ack = await fixture.owner(method, { ...selector, action: 'acknowledge' })
      assert.equal(ack.result.acknowledged, true)
    }
    assert.equal(terminal, true)
    assert.deepEqual((await fixture.control(child.threadId)).unresolvedCodeModeExecutions, [])
  } else {
    assert.ok(original.cellId == null)
    // Prove the pre-fix path lost the only receiver. Never guess an ID or acknowledge.
    await delay(300)
    assert.deepEqual((await fixture.control(child.threadId)).unresolvedCodeModeExecutions, [original])
  }
  assert.equal(fixture.counts.get('child'), 2)
  const after = await fixture.control(child.threadId)
  assert.equal(after.commandSequence, before.commandSequence)
  assert.equal(after.blockedTools, before.blockedTools)
  assert.equal(fs.existsSync(marker), false)
  assert.deepEqual((await fixture.commands(child.threadId, child.local.custodyId)).commands, [])
  fixture.record('late_assignment_effects', { retained, original, commandSequence: after.commandSequence,
    noNestedEffect: true, helperRequests: fixture.counts.get('child') })
}

async function interruptedCell(fixture, expectation) {
  const { first, child } = await ordinaryChild(fixture)
  await fixture.completed(fixture.root)
  const yielded = fixture.helperEffort === 'max'
  const marker = 'interrupted-' + randomUUID()
  fixture.answer(first, customCall(CELL_CALL, '// @exec: {"yield_time_ms": 30000}\n'
    + (yielded ? 'await yield_control();' : '')
    + `text("${marker}"); await new Promise(resolve => setTimeout(resolve, 60000)); text("too_late")`))
  if (yielded) {
    const next = await fixture.next('child', 2)
    assert.ok(outputFor(next.body, CELL_CALL) !== undefined)
  }
  const cell = await fixture.until(async () => {
    const local = await fixture.control(child.threadId)
    const pending = local.unresolvedCodeModeExecutions.find(c => c.callId === CELL_CALL)
    return pending?.cellId && (yielded || local.admittedTools > 0) ? pending : null
  }, 'expected the original active child cell')
  assert.equal(cell.turnId, await fixture.activeTurn(child.threadId))
  const held = await fixture.control(fixture.root, 'hold')
  assert.deepEqual(held.unresolvedCodeModeExecutions, [])
  await fixture.rpc.request('turn/interrupt', { threadId: child.threadId, turnId: cell.turnId })
  await fixture.completed(child.threadId, 'interrupted')
  const local = await fixture.until(async () => {
    const value = await fixture.control(child.threadId)
    return value.held && !value.familyActiveInference && !value.familyAdmittedTools ? value : null
  }, 'helper family did not stop after interruption')
  assert.equal(local.custodyId, child.local.custodyId)
  assert.deepEqual(local.unresolvedCodeModeExecutions, [cell])
  assert.equal(fixture.counts.get('child'), yielded ? 2 : 1)
  const identity = { threadId: child.threadId, custodyId: child.local.custodyId,
    operationId: 'interrupted-helper-' + randomUUID() }
  const selector = { ...identity, turnId: cell.turnId, callId: CELL_CALL, cellId: cell.cellId }
  const method = 'thread/managed/codeMode'
  const collected = await fixture.owner(method, { ...selector, action: 'poll' })
  assert.deepEqual(await fixture.owner(method, { ...identity, action: 'readOperation' }), collected)
  const result = collected.result
  assert.equal(result.cellId, cell.cellId)
  assert.equal(result.turnId, cell.turnId)
  assert.equal(result.callId, CELL_CALL)
  assert.equal(result.acknowledged, false)
  fixture.record('interrupted_original_cell', { yielded, source: result.source, terminal: result.terminal,
    runtime: Object.keys(result.runtimeResponse), outputRetained: JSON.stringify(result.runtimeResponse).includes(marker) })
  if (expectation === 'historical-loss') {
    assert.equal(result.source, 'missing')
    assert.equal(result.terminal, false)
    return
  }
  assert.equal(result.source, 'live')
  assert.equal(result.terminal, true)
  assert.deepEqual(Object.keys(result.runtimeResponse), ['Terminated'])
  assert.ok(!JSON.stringify(result.runtimeResponse).includes('too_late'))
  assert.deepEqual((await fixture.control(child.threadId)).unresolvedCodeModeExecutions, [cell])
  const acknowledged = await fixture.owner(method, { ...selector, action: 'acknowledge' })
  assert.equal(acknowledged.result.acknowledged, true)
  assert.deepEqual((await fixture.control(child.threadId)).unresolvedCodeModeExecutions, [])
  assert.deepEqual((await fixture.control(fixture.root)).unresolvedCodeModeExecutions, [])
}

async function ordinaryChild(fixture) {
  await fixture.launch()
  const first = await fixture.next('child')
  const child = await fixture.member(fixture.root, 'child')
  assert.equal(child.local.activeInference, 1)
  assert.equal(child.local.held, false)
  assert.equal(fixture.counts.get('child'), 1)
  return { first, child }
}

async function checkReopenedHelperNotice(fixture, child, previousCustody, request) {
  const turnId = await fixture.activeTurn(child.threadId)
  const deliveryId = randomUUID()
  const marker = 'stopped-call-original-' + randomUUID()
  const text = JSON.stringify({ kind: 'stopped_scientific_call', body: 'Choose whether the original work still applies.',
    original_read: { tool: 'rh_mission_page', arguments: { handle: marker, offset: 0 } } })
  fixture.privateStoppedCall = { threadId: child.threadId, marker }
  const input = { threadId: child.threadId, executionId: fixture.executionId, custodyId: child.custodyId,
    expectedTurnId: turnId, deliveryId, text }
  const rpc = args => fixture.rpc.request('thread/managed/input', { ...input, ...args })
  await fixture.rpc.rejected('thread/managed/input', { ...input, action: 'prepare', custodyId: previousCustody })
  await fixture.rpc.rejected('thread/managed/input', { ...input, action: 'prepare', threadId: fixture.root, custodyId: fixture.rootCustody })
  const prepared = await rpc({ action: 'prepare' })
  assert.equal(prepared.state, 'prepared')
  const locator = prepared.locator
  assert.equal(locator.expectedTurnId, turnId)
  // Keep the original operation blocked across notice delivery. Only the private
  // canonical input can wake this child; unrelated helpers must never see it.
  const original = 'reopened-helper-filter'
  fixture.answer(request, customCall(original, '// @exec: {"yield_time_ms": 1}\n'
    + `await tools.${PROBE}({}); text("ordinary child tool work completed");`))
  const probe = await fixture.rpc.receive(item => item.method === 'item/tool/call'
    && item.params?.threadId === child.threadId && item.params?.tool === PROBE)
  const yielded = await fixture.next('child', 3)
  const cell = (await fixture.control(child.threadId)).unresolvedCodeModeExecutions.find(c => c.callId === original)
  assert.ok(cell?.cellId)
  assert.ok(JSON.stringify(outputFor(yielded.body, original)).includes(`Script running with cell ID ${cell.cellId}`))
  const waitId = 'reopened-helper-wait'
  const queuedBeforeWait = fixture.helperEffort === 'max'
  const wait = () => fixture.answer(yielded, functionCall(waitId, 'wait', { cell_id: cell.cellId }))
  if (!queuedBeforeWait) {
    wait()
    await fixture.until(async () => (await fixture.control(child.threadId)).admittedToolCalls.some(call =>
      call.turnId === turnId && call.callId === waitId && call.handler === 'code_mode_wait'),
    'helper did not start its original wait')
  }
  const started = Date.now()
  const submitted = await rpc({ action: 'append', locator })
  assert.equal(submitted.state, 'queued')
  const replay = await rpc({ action: 'append', locator })
  assert.ok(['queued', 'accepted'].includes(replay.state))
  if (queuedBeforeWait) wait()
  const visible = await fixture.next('child', 4)
  assert.ok(Date.now() - started < 5000, 'private notice waited for a timed model poll')
  assert.ok(JSON.stringify(outputFor(visible.body, waitId)).includes(`Script running with cell ID ${cell.cellId}`))
  const messages = visible.body.input.filter(item => item.role === 'user'
    && Array.isArray(item.content) && item.content.some(part => part.text === text))
  assert.equal(messages.length, 1, 'the first eligible helper provider request must contain exactly one original notice')
  const confirmed = await rpc({ action: 'reconcile', locator, limit: 64 })
  assert.equal(confirmed.state, 'accepted')
  assert.equal(confirmed.contextApplied, true)
  assert.equal(confirmed.nativeItemId, locator.nativeItemId)
  const collectId = 'reopened-helper-collect'
  fixture.answer(visible, functionCall(collectId, 'wait', { cell_id: cell.cellId }))
  fixture.rpc.send({ id: probe.id, result: { success: true, contentItems: [{ type: 'inputText', text: 'ordinary computation' }] } })
  const collected = await fixture.next('child', 5)
  const output = JSON.stringify(outputFor(collected.body, collectId))
  assert.ok(output.includes('Script completed') && output.includes('ordinary child tool work completed'),
    'helper did not collect the original computation after the private notice')
  assert.deepEqual((await fixture.control(child.threadId)).unresolvedCodeModeExecutions, [])
  fixture.helperNoticeVerified = true
  fixture.record('reopened_helper_notice_in_model_input', { threadId: child.threadId, turnId, deliveryId,
    ordinaryToolCallId: probe.params.callId, originalLocator: locator.nativeItemId, occurrences: messages.length,
    queuedBeforeWait, originalCell: cell.cellId, collectedOriginal: true })
  return collected
}

// This targeted scenario exercises the native collaboration tool itself. Neither a
// Host dynamic message nor an injected developer instruction proves this handoff.
async function heldReport(fixture, expectation) {
  const payload = 'fixture-sealed-report-' + randomUUID()
  const liveControl = 'fixture-live-report-' + randomUUID()
  const callId = 'held-child-report'
  const matches = (items, contents) => (items ?? []).filter(item => item.type === 'agent_message'
    && item.author === '/root/child' && item.recipient === '/root'
    && item.content?.some(part => part.type === 'encrypted_content' && part.encrypted_content === contents))
  await fixture.launch()
  const child = await fixture.member(fixture.root, 'child')
  const first = await fixture.next('child')
  await fixture.completed(fixture.root)
  // Confirm the selector on a live control. A zero when reproducing the loss
  // would mean little if the fixture could never find a valid native report.
  fixture.answer(first, functionCall('live-child-report', 'send_message', { target: '/root', message: liveControl }))
  const original = await fixture.next('child', 2)
  fixture.captureReportProbe = true
  async function nextParentRound(label) {
    const sequence = (fixture.counts.get('root') ?? 0) + 1
    await fixture.rpc.request('turn/start', { threadId: fixture.root, input: input(label) })
    return fixture.next('root', sequence)
  }
  let live = await nextParentRound('Read live findings')
  if (matches(live.body.input, liveControl).length === 0) {
    const sequence = live.sequence + 1
    fixture.answer(live, customCall('parent-boundary', 'text(1)'))
    live = await fixture.next('root', sequence)
  }
  assert.equal(matches(live.body.input, liveControl).length, 1, 'live control missing from parent model input')
  assert.equal(matches(live.body.input, payload).length, 0)
  fixture.answer(live, message('Parent received live control'))
  await fixture.completed(fixture.root)
  const turnId = await fixture.activeTurn(child.threadId)
  const preHoldRequests = fixture.requests.length
  await fixture.control(fixture.root, 'hold')
  fixture.answer(original, functionCall(callId, 'send_message', { target: '/root', message: payload }))
  const after = await fixture.until(async () => {
    const v = await fixture.control(child.threadId)
    return v.waitingInference > 0 && v.activeInference === 0 && v.admittedTools === 0 ? v : null
  }, 'helper did not finish the report attempt inside the family hold')
  assert.equal(fixture.requests.length, preHoldRequests, 'held report activated a model')
  if (expectation === 'historical-loss') assert.ok(after.blockedTools > 0)
  await fixture.rpc.request('turn/interrupt', { threadId: child.threadId, turnId })
  await fixture.completed(child.threadId, 'interrupted')
  await fixture.coldRestartHeld()
  const recovered = await fixture.member(fixture.root, 'child')
  assert.equal(recovered.threadId, child.threadId)
  await fixture.until(async () => (await fixture.control(recovered.threadId)).helperRetirementEligible,
    'interrupted original helper did not become eligible for retirement in recovered custody')
  const args = { helperThreadId: child.threadId, expectedCustodyId: recovered.custodyId, operationId: randomUUID() }
  const retired = await fixture.control(fixture.root, 'retire_helper', args)
  assert.equal(retired.helperRetirement?.threadId, child.threadId)
  assert.equal(retired.helperRetirement?.closed, true)
  assert.equal(fixture.requests.length, preHoldRequests)
  for (let round = 1; round <= 2; round++) {
    await fixture.control(fixture.root, 'release')
    const request = await nextParentRound('Read retained findings ' + round)
    assert.equal(matches(request.body.input, liveControl).length, 1, 'live control missing after recovery')
    const count = matches(request.body.input, payload).length
    assert.equal(count, expectation === 'historical-loss' ? 0 : 1,
      'unexpected count of exact original child-attributed reports in parent model input')
    fixture.record('original_parent_report_check', { threadId: fixture.root, originalChild: child.threadId,
      round, count, reportSha256: hash(payload), childRequests: fixture.counts.get('child') })
    fixture.answer(request, message('Parent read complete'))
    await fixture.completed(fixture.root)
    await fixture.control(fixture.root, 'hold')
  }
  assert.equal(fixture.counts.get('child'), 2, 'the retired author was asked to regenerate its report')
}


// Exercise the actual nested dynamic request on both sides of a parent/child
// boundary. The original PTY fixture still verifies administrative control.
async function liveOwnedInterrupts(fixture, child, continuation) {
  const method = 'thread/managed/command'
  const tool = 'rh_mission_calculation'
  const local = { threadId: child.threadId, custodyId: child.custodyId }
  await fixture.control(fixture.root, 'release')
  await fixture.completed(fixture.root)
  fixture.captureReportProbe = true
  // Both marks are durable evidence in the retained transcript even after
  // write_stdin consumes the output for one of the tests.
  const launches = [false, true].map(tty => {
    const label = tty ? 'PTY' : 'PIPE'
    const program = [
      'import time',
      'try:',
      ' print("BEFORE_' + label + '", flush=True)',
      ' time.sleep(75)',
      'except KeyboardInterrupt:',
      ' print("PARTIAL_' + label + '", flush=True)',
      ' raise SystemExit(130)',
      'raise SystemExit(123)',
    ].join('\n')
    return { cmd: "exec python3 -I -B -u -c '" + program + "'", shell: '/bin/sh',
      tty, login: false, workdir: fixture.workspace, yield_time_ms: 500, max_output_tokens: 128 }
  })
  const prefix = '// @exec: {"yield_time_ms": 30000, "max_output_tokens": 500}\n'
  fixture.answer(continuation, customCall('launch-pair', prefix
    + launches.map(options => 'text(await tools.exec_command(' + JSON.stringify(options) + '));').join('\n')))
  const waiting = await fixture.next('child', continuation.sequence + 1)
  const choices = (await fixture.commands(child.threadId, child.custodyId)).commands
  assert.equal(choices.length, 3, 'two new live commands and the original completed command expected')
  const [pipe, tty] = choices.slice(1).map(({ itemId, processId }) => ({ ...local, itemId, processId }))
  let pollCount = 0
  async function poll(selected) {
    return (await fixture.owner(method, { ...selected, operationId: 'live-read-' + (++pollCount), action: 'poll' })).result
  }
  for (const [selected, label] of [[pipe, 'PIPE'], [tty, 'PTY']]) {
    const observed = await poll(selected)
    assert.equal(observed.exited, false)
    assert.ok(observed.output.includes('BEFORE_' + label))
  }

  async function interrupt(call, member, selected, label) {
    const id = 'present-' + label
    const args = { action: 'interrupt', plan: { interruptOwned: true },
      execution_id: fixture.executionId, native_thread_id: selected.threadId,
      custody_id: selected.custodyId, item_id: selected.itemId, process_id: selected.processId }
    fixture.answer(call, customCall(id, prefix + 'text(await tools.' + tool + '(' + JSON.stringify(args) + '));'))
    const request = await fixture.rpc.receive(item => item.method === 'item/tool/call'
      && item.params?.threadId === member.threadId && item.params.tool === tool)
    const requester = { ...member, turnId: request.params.turnId, callId: request.params.callId }
    const target = { executionId: fixture.executionId, ...selected, operationId: 'interrupt-' + label,
      requester, action: 'interruptOwned' }
    const admitted = await fixture.control(member.threadId)
    assert.ok(admitted.admittedToolCalls.some(item => item.handler === 'dynamic'
      && item.turnId === requester.turnId && item.callId === requester.callId && item.sourceCellId))
    const reject = async (suffix, overrides) => {
      await fixture.rpc.rejected(method, { ...target, operationId: target.operationId + suffix, ...overrides })
    }
    await reject('-no-requester', { requester: undefined })
    await reject('-old-requester', { requester: { ...requester, custodyId: 'old' } })
    await reject('-old-call', { requester: { ...requester, callId: 'old' } })
    await reject('-old-target', { custodyId: 'replaced' })
    await reject('-foreign', { executionId: 'foreign' })
    await reject('-admin', { action: 'interrupt', requester: undefined })
    await reject('-input', { chars: 'no' })
    if (label === 'PIPE') {
      // The other *real* command has the same family, same launching helper,
      // same custody and turn. Only the exact command named by this call passes.
      await reject('-wrong-target', tty)
      await fixture.control(fixture.root, 'hold')
      await reject('-held', {})
      assert.equal((await fixture.control(member.threadId)).held, true)
      await fixture.control(fixture.root, 'release')
    }
    const effect = await fixture.owner(method, target)
    assert.equal(effect.result.controlApplied, true)
    assert.equal(effect.result.snapshotMode, 'operation')
    assert.ok(effect.result.output.includes('BEFORE_' + label))
    assert.deepEqual(await fixture.rpc.request(method, target), effect, 'an operation replay lost its original receipt')
    await reject('-repeated', {})
    const read = { ...local, executionId: fixture.executionId, operationId: target.operationId, action: 'readOperation' }
    assert.deepEqual(await fixture.rpc.request(method, read), effect)
    fixture.rpc.send({ id: request.id, result: { success: true,
      contentItems: [{ type: 'inputText', text: 'Requested only ' + label }] } })
    const next = await fixture.next(call.actor, call.sequence + 1)
    assert.ok(JSON.stringify(outputFor(next.body, id)).includes('Requested only ' + label))
    const exit = await fixture.until(async () => {
      const observation = await poll(selected)
      return observation.exited && observation.descendantStatus === 'settled' ? observation : null
    }, 'missing original process terminal receipt for ' + label)
    assert.equal(exit.exitCode, 130)
    assert.ok(exit.output.includes('BEFORE_' + label) && exit.output.includes('PARTIAL_' + label))
    await reject('-completed-request', {})
    fixture.record('live_owned_interrupt', { label, owner: call.actor, keptPartial: true, descendantStatus: exit.descendantStatus })
    return next
  }

  const nextRoot = (fixture.counts.get('root') ?? 0) + 1
  await fixture.rpc.request('turn/start', { threadId: fixture.root, input: input('Review helper calculation') })
  const rootCall = await fixture.next('root', nextRoot)
  // Real, pending output collection must not pin the owner behind an empty
  // stdout read for the selected process. The poll still owns its terminal.
  fixture.answer(waiting, customCall('live-poll', prefix + 'text(await tools.write_stdin('
    + JSON.stringify({ session_id: Number(pipe.processId), chars: '', yield_time_ms: 25000, max_output_tokens: 128 }) + '));'))
  await fixture.until(async () => (await fixture.control(child.threadId)).admittedToolCalls
    .some(item => item.toolName === 'write_stdin' && item.sourceCellId),
  'waiting helper never entered the ordinary write_stdin poll')
  const rootContinuation = await interrupt(rootCall, { threadId: fixture.root, custodyId: fixture.rootCustody }, pipe, 'PIPE')
  const helperContinuation = await fixture.next('child', waiting.sequence + 1)
  assert.ok(JSON.stringify(outputFor(helperContinuation.body, 'live-poll')).includes('PARTIAL_PIPE'))
  assert.equal((await poll(tty)).exited, false, 'sibling command stopped with the selected one')
  const finalChild = await interrupt(helperContinuation, local, tty, 'PTY')
  fixture.answer(rootContinuation, message('Parent retained its live turn and original command receipt'))
  await fixture.completed(fixture.root)
  fixture.answer(finalChild, message('Child commands and code-mode custody collected'))
  await fixture.completed(child.threadId)
}

async function runScenario(fixture) {
  if (fixture.caseName === 'late_spawn_joins_held_family') {
    await fixture.launch()
    const rootRequest = await fixture.next('root')
    // Match upstream's thread_unload test. The root's writer already exists.
    // Creation of a new persistent thread acquires this coordinator shared,
    // after spawn admission and before managed family membership. On Linux
    // flock stays with the inherited open file description until final close.
    const coordinator = path.join(fixture.codex, 'thread-writer-locks', '.coordination.lock')
    const fd = fs.openSync(coordinator, fs.constants.O_RDWR | fs.constants.O_NOFOLLOW)
    // Pinned ToolName Display concatenates nondefault namespace and name.
    const rootSpawn = call => call.toolName === 'collaborationspawn_agent' && call.callId === 'root-spawn'
    let admitted, held
    try {
      assert.ok(fs.fstatSync(fd).isFile())
      const lock = spawnSync('/usr/bin/python3', ['-I', '-B', '-c',
        'import fcntl; fcntl.flock(3, fcntl.LOCK_EX)'], {
        stdio: ['ignore', 'ignore', 'pipe', fd], timeout: 5000, encoding: 'utf8',
      })
      if (lock.error) throw lock.error
      assert.equal(lock.status, 0, 'failed to acquire fixture writer coordinator: ' + lock.stderr)
      const expires = Date.now() + 5000
      fixture.answerRoot(rootRequest)
      admitted = await fixture.until(async () => {
        assert.ok(Date.now() < expires, 'spawn did not reach admission inside the writer barrier')
        const current = await fixture.control(fixture.root)
        assert.equal(current.helperMembers.length, 0,
          'late-spawn ordering was not observed: child materialized before the admitted-spawn hold')
        return current.admittedToolCalls.some(rootSpawn) ? current : null
      }, 'native spawn was not observed inside the admission barrier')
      assert.equal(admitted.held, false)
      held = await fixture.control(fixture.root, 'hold')
      assert.equal(held.held, true)
      assert.equal(held.helperMembers.length, 0,
        'late-spawn ordering was not observed: child materialized before the hold became effective')
      assert.ok(held.admittedToolCalls.some(rootSpawn))
      fixture.record('admitted_spawn_held_before_membership', { callId: 'root-spawn', helperCount: 0 })
    } finally {
      fs.closeSync(fd)
    }
    const child = await fixture.member(fixture.root, 'child')
    assert.equal(child.local.held, true)
    await fixture.until(async () => (await fixture.control(child.threadId)).waitingInference > 0,
      'late child did not wait at held inference admission')
    assert.equal(fixture.counts.get('child') ?? 0, 0, 'late child reached provider while family was held')
    fixture.record('admitted_spawn_joined_held_family', { admittedGeneration: admitted.helperGeneration,
      heldGeneration: held.helperGeneration, childThreadId: child.threadId })
    await fixture.control(fixture.root, 'release')
    fixture.answer(await fixture.next('child'), message('Late child completed after release'))
    await fixture.completed(child.threadId)
    return
  }
  const { first, child } = await ordinaryChild(fixture)
  if (fixture.caseName === 'child_inherits_before_first_inference') {
    assert.equal(child.local.executionId, fixture.executionId)
    fixture.record('inherited_before_first_response', { threadId: child.threadId,
      parentThreadId: fixture.root, actualWireEffort: first.effort,
      familyActiveInference: child.local.familyActiveInference })
    fixture.answer(first, message('Inherited native helper completed'))
    await fixture.completed(child.threadId)
  } else if (fixture.caseName === 'held_family_blocks_child_inference') {
    // The authentic catalog exposes ordinary tools through code mode. Keep the
    // dynamic call inside the offered exec tool instead of inventing a direct
    // model-visible tool. Its native call and cell identities remain distinct.
    fixture.answer(first, customCall('child-probe', `text(await tools.${PROBE}({}));`))
    const probe = await fixture.rpc.receive(item => item.method === 'item/tool/call'
      && item.params?.threadId === child.threadId && item.params?.tool === PROBE)
    const holding = await fixture.control(fixture.root, 'hold')
    assert.equal(holding.held, true)
    const active = await fixture.control(child.threadId)
    const probeCall = active.admittedToolCalls.find(call => call.callId === probe.params.callId
      && call.turnId === probe.params.turnId && call.handler === 'dynamic')
    assert.ok(probeCall?.sourceCellId && probeCall.sourceRuntimeToolCallId,
      'nested dynamic probe omitted its actual native code-mode lineage')
    assert.ok(active.unresolvedCodeModeExecutions.some(cell => cell.callId === 'child-probe'
      && cell.cellId === probeCall.sourceCellId && cell.turnId === probe.params.turnId))
    fixture.rpc.send({ id: probe.id, result: { success: true, contentItems: [{ type: 'inputText', text: 'original child probe completed' }] } })
    const waiting = await fixture.until(async () => {
      const current = await fixture.control(child.threadId)
      return current.held && current.waitingInference > 0 && current.activeInference === 0 && current.admittedTools === 0 ? current : null
    }, 'held child did not stop before its next model request')
    assert.ok(waiting.familyWaitingInference > 0)
    assert.equal(fixture.counts.get('child'), 1)
    await fixture.control(fixture.root, 'release')
    fixture.answer(await fixture.next('child', 2), message('Child inference continued after release'))
    await fixture.completed(child.threadId)
  } else if (fixture.caseName === 'held_family_blocks_child_tools') {
    await fixture.control(fixture.root, 'hold')
    fixture.answer(first, customCall('forbidden-child-command', `text(await tools.exec_command(${JSON.stringify({
      cmd: 'printf forbidden > forbidden-helper-effect', workdir: fixture.workspace,
      shell: '/bin/sh', login: false, yield_time_ms: 1000, max_output_tokens: 100,
    })}));`))
    const rejected = await fixture.until(async () => {
      const current = await fixture.control(child.threadId)
      return current.blockedTools > 0 && current.waitingInference > 0 ? current : null
    }, 'held child tool did not reach the native rejection fence')
    assert.equal(rejected.admittedTools, 0)
    assert.equal(fs.existsSync(path.join(fixture.workspace, 'forbidden-helper-effect')), false)
    assert.equal(fixture.counts.get('child'), 1)
    await fixture.control(fixture.root, 'release')
    fixture.answer(await fixture.next('child', 2), message('Blocked helper tool was not retried'))
    await fixture.completed(child.threadId)
  } else if (fixture.caseName === 'child_has_distinct_custody') {
    const operationId = randomUUID()
    const pendingRetirement = { helperThreadId: child.threadId, expectedCustodyId: child.custodyId, operationId }
    assert.equal((await fixture.control(child.threadId)).helperRetirementEligible, false)
    assert.equal((await fixture.control(fixture.root)).helperRetirementEligible, undefined)
    await fixture.control(fixture.root, 'hold')
    await fixture.rpc.rejected('thread/managed/control', { threadId: fixture.root,
      executionId: fixture.executionId, action: 'retire_helper', ...pendingRetirement })
    const original = await fixture.control(fixture.root, 'read_helper_retirement', pendingRetirement)
    assert.equal(original.helperRetirementUnattempted, true)
    assert.equal(original.helperRetirement, undefined)
    await fixture.rpc.rejected('thread/managed/control', { threadId: fixture.root,
      executionId: fixture.executionId, action: 'read_helper_retirement', ...pendingRetirement,
      expectedCustodyId: fixture.rootCustody })
    await fixture.control(fixture.root, 'release')
    assert.notEqual(child.local.custodyId, fixture.rootCustody)
    await fixture.rpc.rejected('thread/managed/control', { threadId: child.threadId,
      executionId: fixture.executionId, action: 'release' })
    await fixture.rpc.rejected('thread/managed/control', { threadId: child.threadId,
      executionId: `${fixture.executionId}-wrong`, action: 'read' })
    await fixture.rpc.rejected('thread/managed/commands', { threadId: child.threadId,
      executionId: fixture.executionId, custodyId: fixture.rootCustody, afterCommandSequence: 0, limit: 64 })
    assert.deepEqual((await fixture.commands(child.threadId, child.local.custodyId)).commands, [])
    fixture.answer(first, message('Exact child custody confirmed'))
    await fixture.completed(child.threadId)
    await fixture.completed(fixture.root)
    await fixture.until(async () => {
      const current = await fixture.control(fixture.root)
      return current.familyAdmittedTools === 0 && current.familyActiveInference === 0
        && current.familyWaitingInference === 0 && current.familyActiveOwnerOperations === 0
    }, 'family did not settle before explicit helper retirement')
    const { operands, receipt } = await fixture.retireHelper(child, 'Exact child custody confirmed', operationId)
    await fixture.control(fixture.root, 'release')
    await fixture.rpc.request('turn/start', { threadId: fixture.root, input: input(`${MARKERS.root}\n${RESUME}`) })
    const reopenedRequest = await fixture.next('child', 2)
    assert.ok(JSON.stringify(reopenedRequest.body.input).includes('Exact child custody confirmed'),
      'reopening the original helper lost retained output')
    assert.ok(JSON.stringify(reopenedRequest.body.input).includes(RESUME))
    const reopened = await fixture.member(fixture.root, 'child')
    assert.equal(reopened.threadId, child.threadId)
    assert.notEqual(reopened.custodyId, child.custodyId)
    assert.notEqual(reopened.closed, true)
    await fixture.control(fixture.root, 'hold')
    const historical = await fixture.control(fixture.root, 'read_helper_retirement', operands)
    assert.deepEqual(historical.helperRetirement, receipt,
      'reopened helper replaced the original retirement outcome')
    assert.equal(historical.helperMembers.find(item => item.threadId === child.threadId)?.custodyId,
      reopened.custodyId)
    const oldReplay = await fixture.control(fixture.root, 'retire_helper', operands)
    assert.deepEqual(oldReplay.helperRetirement, receipt)
    assert.equal(oldReplay.helperMembers.find(item => item.threadId === child.threadId)?.custodyId,
      reopened.custodyId)
    assert.notEqual(oldReplay.helperMembers.find(item => item.threadId === child.threadId)?.closed, true,
      'replaying old retirement stopped the new helper custody')
    const stillRunning = await fixture.control(child.threadId)
    assert.equal(stillRunning.custodyId, reopened.custodyId)
    assert.equal(stillRunning.activeInference, 1)
    await fixture.rpc.rejected('thread/managed/commands', { threadId: child.threadId,
      executionId: fixture.executionId, custodyId: child.custodyId, afterCommandSequence: 0, limit: 64 })
    fixture.record('retired_helper_reopened', { threadId: child.threadId, parentThreadId: fixture.root,
      newCustody: true, originalRetirementReceiptRetained: true, oldCustodyRejected: true,
      oldRetirementReplayPreservedNewExecution: true })
    await fixture.control(fixture.root, 'release')
    const informed = await checkReopenedHelperNotice(fixture, reopened, child.custodyId, reopenedRequest)
    fixture.answer(informed, message('Original helper reopened with new custody'))
    await fixture.completed(child.threadId)
    await fixture.completed(fixture.root)
  } else if (fixture.caseName === 'child_command_and_code_mode_custody') {
    const command = 'printf HELPER_COMMAND_STARTED; IFS= read -r action; [ "$action" = finish ] || exit 23; printf HELPER_COMMAND_FINISHED'
    const code = '// @exec: {"yield_time_ms": 10000, "max_output_tokens": 500}\n'
      + `text(await tools.exec_command(${JSON.stringify({ cmd: command, workdir: fixture.workspace,
        shell: '/bin/sh', login: false, tty: true, yield_time_ms: 1000, max_output_tokens: 100 })}));\n`
      + 'yield_control(); await new Promise(resolve => setTimeout(resolve, 5000));\ntext("HELPER_CODE_MODE_FINISHED");'
    fixture.answer(first, customCall(CELL_CALL, code))
    const continuation = await fixture.next('child', 2)
    assert.ok(outputFor(continuation.body, CELL_CALL) !== undefined, 'yielded native cell omitted its original output')
    await fixture.control(fixture.root, 'hold')
    const local = await fixture.control(child.threadId)
    const originalCell = local.unresolvedCodeModeExecutions.find(cell => cell.callId === CELL_CALL)
    assert.ok(originalCell?.cellId, 'child code-mode cell was not retained in its actual custody')
    const registered = await fixture.commands(child.threadId, child.local.custodyId)
    assert.equal(registered.commands.length, 1)
    const originalCommand = registered.commands[0]
    assert.ok(originalCommand.itemId && originalCommand.processId)
    assert.equal(originalCommand.turnId, originalCell.turnId)
    const root = await fixture.control(fixture.root)
    assert.deepEqual(root.unresolvedCodeModeExecutions, [], 'child cell was falsely attributed to root')
    assert.deepEqual((await fixture.commands(fixture.root, fixture.rootCustody)).commands, [], 'child command was falsely attributed to root')
    // Complete this original TTY command cooperatively, leaving its namespace
    // supervisor alive to reap and report descendants. Abrupt termination has
    // intentionally unestablished settlement (covered by the managed verifier).
    const finished = await fixture.owner('thread/managed/command', { threadId: child.threadId,
      custodyId: child.local.custodyId, operationId: 'helper-command-finish', itemId: originalCommand.itemId,
      processId: originalCommand.processId, action: 'write', chars: 'finish\n' })
    assert.equal(finished.result?.controlApplied, true)
    let terminalPoll = 0
    const settled = await fixture.until(async () => {
      const observed = await fixture.owner('thread/managed/command', { threadId: child.threadId,
        custodyId: child.local.custodyId, operationId: `helper-command-terminal-${++terminalPoll}`,
        itemId: originalCommand.itemId, processId: originalCommand.processId, action: 'poll' })
      return observed.result?.exited && observed.result?.descendantStatus === 'settled' ? observed : null
    }, 'original helper command descendants remain unestablished after cooperative completion')
    assert.equal(settled.result.exitCode, 0)
    assert.ok(settled.result.output.includes('HELPER_COMMAND_FINISHED'))
    fixture.record('original_helper_command_settled', { sandbox: fixture.sandbox,
      completion: 'original_owner_stdin_cooperative_finish', itemId: originalCommand.itemId,
      processId: originalCommand.processId, descendantStatus: settled.result.descendantStatus })
    const selector = { threadId: child.threadId, custodyId: child.local.custodyId,
      turnId: originalCell.turnId, callId: originalCell.callId, cellId: originalCell.cellId }
    let terminal = false
    let ordinal = 0
    let output = ''
    await fixture.until(async () => {
      const operationId = `helper-cell-poll-${++ordinal}`
      const collected = await fixture.owner('thread/managed/codeMode', { ...selector, operationId, action: 'poll' })
      assert.equal(collected.result?.source, 'live')
      assert.equal(collected.result?.cellId, originalCell.cellId)
      const variants = Object.keys(collected.result.runtimeResponse)
      assert.equal(variants.length, 1)
      assert.ok(['Yielded', 'Result'].includes(variants[0]))
      for (const item of collected.result.runtimeResponse[variants[0]].content_items ?? []) {
        assert.equal(item.type, 'input_text')
        output += item.text
      }
      freshJSON(path.join(fixture.directory, `${operationId}.json`), collected)
      const acknowledged = await fixture.owner('thread/managed/codeMode', { ...selector, operationId, action: 'acknowledge' })
      assert.equal(acknowledged.result?.acknowledged, true)
      terminal = collected.result.terminal
      return terminal
    }, 'original helper code-mode execution did not finish')
    assert.ok(output.includes('HELPER_CODE_MODE_FINISHED'), 'original yielded cell result was lost')
    assert.deepEqual((await fixture.control(child.threadId)).unresolvedCodeModeExecutions, [])
    await liveOwnedInterrupts(fixture, child, continuation)
  } else if (fixture.caseName === 'helper_interrupt_and_resume') {
    // The parent's post-spawn inference must finish before holding the family;
    // otherwise awaiting it under the shared hold would deadlock this fixture.
    await fixture.completed(fixture.root)
    await fixture.control(fixture.root, 'hold')
    const turnId = await fixture.activeTurn(child.threadId)
    await fixture.rpc.request('turn/interrupt', { threadId: child.threadId, turnId })
    await fixture.completed(child.threadId, 'interrupted')
    assert.equal((await fixture.control(child.threadId)).custodyId, child.local.custodyId)
    await fixture.control(fixture.root, 'release')
    await fixture.rpc.request('turn/start', { threadId: fixture.root, input: input(`${MARKERS.root}\n${RESUME}`) })
    const resumed = await fixture.next('child', 2)
    assert.ok(JSON.stringify(resumed.body.input).includes(RESUME), 'helper did not receive the exact resumed task')
    const same = await fixture.member(fixture.root, 'child')
    assert.equal(same.threadId, child.threadId)
    assert.equal(same.custodyId, child.custodyId)
    fixture.answer(resumed, message('Same helper resumed and completed'))
    await fixture.completed(child.threadId)
    await fixture.completed(fixture.root)
    await fixture.until(async () => {
      const current = await fixture.control(fixture.root)
      return current.familyAdmittedTools === 0 && current.familyActiveInference === 0
        && current.familyWaitingInference === 0 && current.familyActiveOwnerOperations === 0
    }, 'warm helper did not settle before cold recovery')
    const { recovered } = await fixture.coldRestartHeld()
    assert.equal(recovered.helperMembers.length, 1)
    const coldChild = await fixture.member(fixture.root, 'child')
    assert.equal(coldChild.threadId, child.threadId)
    assert.notEqual(coldChild.custodyId, child.custodyId)
    assert.equal(coldChild.local.held, true)
    assert.equal(coldChild.local.activeInference, 0)
    await fixture.rpc.rejected('thread/managed/commands', { threadId: child.threadId,
      executionId: fixture.executionId, custodyId: child.custodyId, afterCommandSequence: 0, limit: 64 })
    assert.equal(fixture.counts.get('child'), 2)
    await fixture.control(fixture.root, 'release')
    await fixture.rpc.request('turn/start', { threadId: fixture.root, input: input(`${MARKERS.root}\n${COLD_RESUME}`) })
    const coldRequest = await fixture.next('child', 3)
    assert.ok(JSON.stringify(coldRequest.body.input).includes(COLD_RESUME))
    assert.ok(JSON.stringify(coldRequest.body.input).includes('Same helper resumed and completed'),
      'cold helper effort transition lost original retained conversation content')
    assert.equal((await fixture.member(fixture.root, 'child')).threadId, child.threadId)
    fixture.answer(coldRequest, message('Cold-recovered original helper completed'))
    await fixture.completed(child.threadId)
    await fixture.completed(fixture.root)
  } else if (fixture.caseName === 'family_quiescence_census') {
    fixture.answer(first, functionCall('child-spawn-grandchild', 'spawn_agent', {
      task_name: 'grandchild', message: MARKERS.grandchild, fork_turns: 'none',
    }))
    const grandchildRequest = await fixture.next('grandchild')
    const grandchild = await fixture.member(child.threadId, 'grandchild')
    const childContinued = await fixture.next('child', 2)
    fixture.answer(childContinued, message('Child completed with its helper still active'))
    await fixture.completed(child.threadId)
    await fixture.completed(fixture.root)
    const before = await fixture.control(fixture.root, 'hold')
    assert.equal(before.helperMembers.length, 2)
    assert.equal(new Set([fixture.rootCustody, child.custodyId, grandchild.custodyId]).size, 3)
    assert.equal(before.activeInference, 0)
    assert.ok(before.familyActiveInference > 0)
    fixture.answer(grandchildRequest, message('Grandchild completed under shared hold'))
    await fixture.completed(grandchild.threadId)
    const settled = await fixture.until(async () => {
      const current = await fixture.control(fixture.root)
      return current.familyAdmittedTools === 0 && current.familyActiveInference === 0
        && current.familyWaitingInference === 0 && current.familyActiveOwnerOperations === 0 ? current : null
    }, 'native family did not reach observed quiescence')
    assert.equal(settled.held, true)
    assert.equal(settled.helperMembers.length, 2, 'completed child custody vanished from family inventory')
    for (const member of settled.helperMembers) {
      const current = await fixture.control(member.threadId)
      assert.equal(current.custodyId, member.custodyId)
      assert.equal(current.held, true)
      assert.equal(current.activeInference, 0)
      assert.equal(current.admittedTools, 0)
      assert.deepEqual(current.unresolvedCodeModeExecutions, [])
      assert.deepEqual((await fixture.commands(member.threadId, member.custodyId)).commands, [])
    }
    const after = await fixture.control(fixture.root)
    assert.equal(after.helperGeneration, settled.helperGeneration)
    assert.deepEqual(after.helperMembers, settled.helperMembers)
    fixture.record('family_quiescence_observed', { helperGeneration: after.helperGeneration,
      helperThreadIds: after.helperMembers.map(member => member.threadId),
      coverage: after.helpersCoverage })
    await fixture.retireHelper(grandchild, 'Grandchild completed under shared hold')
    const parentStillPresent = await fixture.control(child.threadId)
    assert.equal(parentStillPresent.custodyId, child.custodyId)
    assert.equal(parentStillPresent.held, true)
    const rootAfterRetirement = await fixture.control(fixture.root)
    assert.equal(rootAfterRetirement.custodyId, fixture.rootCustody)
    assert.equal(rootAfterRetirement.held, true)
    assert.notEqual(rootAfterRetirement.helperMembers.find(item => item.threadId === child.threadId)?.closed, true)
    assert.equal(rootAfterRetirement.helperMembers.find(item => item.threadId === grandchild.threadId)?.closed, true)
    fixture.record('leaf_retirement_preserved_other_members', { rootThreadId: fixture.root,
      continuingParentThreadId: child.threadId, retiredLeafThreadId: grandchild.threadId,
      rootAndParentCustodyUnchanged: true, familyStillHeld: true })
  } else throw new Error('unknown helper fixture case')
}

function argumentsFor(argv) {
  const result = {}
  for (let index = 0; index < argv.length; index += 2) {
    const name = argv[index]
    assert.ok(['--codex', '--work-root', '--result', '--catalog', '--expected-version', '--held-report-expect', '--interrupted-cell-expect'].includes(name), `unsupported argument: ${name}`)
    assert.ok(argv[index + 1] && !Object.hasOwn(result, name), `missing or duplicate argument: ${name}`)
    result[name] = ['--expected-version', '--held-report-expect', '--interrupted-cell-expect'].includes(name) ? argv[index + 1] : path.resolve(argv[index + 1])
  }
  for (const name of ['--codex', '--work-root', '--result', '--catalog', '--expected-version']) assert.ok(result[name], `required argument: ${name}`)
  return result
}

async function main() {
  const args = argumentsFor(process.argv.slice(2))
  assert.equal(process.platform, 'linux', 'native qualification belongs to Linux staging')
  assert.notEqual(process.getuid(), 0, 'native fixture must be unprivileged')
  for (const name of ['OPENAI_API_KEY', 'CODEX_API_KEY', 'OPENAI_ACCESS_TOKEN']) {
    assert.ok(!process.env[name], 'fixture must not inherit provider credentials')
  }
  const binary = fs.realpathSync(args['--codex'])
  assert.ok(fs.statSync(binary).isFile())
  assert.ok(!fs.existsSync(args['--work-root']) && !fs.existsSync(args['--result']), 'fresh fixture and result paths required')
  const catalogBytes = fs.readFileSync(args['--catalog'])
  const catalog = JSON.parse(catalogBytes)
  assert.equal(catalog.models?.length, 1, 'exact single-model release catalog required')
  const model = catalog.models[0]
  assert.equal(model.multi_agent_version, 'v2', 'authentic selected native V2 catalog required')
  assert.equal(model.multi_agent_reasoning_effort, 'xhigh', 'reviewed Ultra mapping changed')
  assert.ok(model.supported_reasoning_levels.some(level => level.effort === 'ultra'))
  assert.ok(model.supported_reasoning_levels.some(level => level.effort === 'max'))
  fs.mkdirSync(args['--work-root'], { recursive: true, mode: 0o700 })
  const cases = []
  const reportExpectation = args['--held-report-expect']
  if (reportExpectation) assert.ok(['historical-loss', 'delivered'].includes(reportExpectation))
  const cellExpectation = args['--interrupted-cell-expect']
  if (cellExpectation) assert.ok(!reportExpectation && ['historical-loss', 'retained', 'assignment-retained', 'assignment-loss'].includes(cellExpectation))
  const selectedCases = reportExpectation ? ['interrupted_helper_report_to_original_parent']
    : cellExpectation?.startsWith('assignment-') ? ['interrupted_helper_before_assignment']
    : cellExpectation ? ['interrupted_helper_cell_to_original_owner'] : CASES
  for (const caseName of selectedCases) {
    const result = { case: caseName, status: 'failed', cleanup_complete: true, variants: [],
      external_model: false, account_accessed: false, mission_opened: false }
    const caseDirectory = path.join(args['--work-root'], caseName)
    fs.mkdirSync(caseDirectory, { mode: 0o700 })
    for (const helperEffort of reportExpectation ? ['ultra'] : ['ultra', 'max']) {
      const variant = { root_effort: 'ultra', helper_effort: helperEffort, status: 'failed',
        cleanup_complete: false, executed: false }
      if (interrupted || cases.some(item => !item.cleanup_complete)
          || result.variants.some(item => !item.cleanup_complete)) {
        Object.assign(variant, { cleanup_complete: true,
          failure: 'not started after interruption or unresolved fixture cleanup' })
        result.variants.push(variant)
        continue
      }
      const directory = path.join(caseDirectory, `root-ultra-helper-${helperEffort}`)
      fs.mkdirSync(directory, { mode: 0o700 })
      const fixture = new Fixture(binary, directory, catalogBytes, model, caseName, helperEffort, args['--expected-version'])
      activeFixture = fixture
      try {
        variant.executed = true
        if (reportExpectation) await heldReport(fixture, reportExpectation)
        else if (cellExpectation?.startsWith('assignment-')) await interruptedAssignment(fixture, cellExpectation)
        else if (cellExpectation) await interruptedCell(fixture, cellExpectation)
        else await runScenario(fixture)
        variant.status = 'passed'
      } catch (error) {
        variant.failure = error?.stack ?? String(error)
      } finally {
        try { Object.assign(variant, await fixture.cleanup()) }
        catch (error) { variant.cleanup_errors = [error?.stack ?? String(error)]; variant.cleanup_complete = false }
        if (!variant.cleanup_complete || variant.unclean_stop) variant.status = 'failed'
        variant.requests = fixture.requests
        variant.observations = fixture.observations
        if (fixture.coldHelperEffort) variant.cold_helper_effort = fixture.coldHelperEffort
        if (fixture.helperRetirementVerified) variant.helper_retirement_verified = true
        if (fixture.helperNoticeVerified) variant.reopened_helper_notice_in_model_input = true
        variant.stderr_tail = fixture.rpc?.stderr ?? ''
        variant.catalog_sha256 = hash(fs.readFileSync(fixture.catalog ?? args['--catalog']))
        assert.equal(variant.catalog_sha256, hash(catalogBytes), 'fixture mutated release catalog')
        freshJSON(path.join(directory, 'result.json'), variant)
        activeFixture = null
        result.variants.push(variant)
        process.stdout.write(JSON.stringify({ name: NAME, case: caseName, helper_effort: helperEffort,
          status: variant.status, cleanup_complete: variant.cleanup_complete }) + '\n')
      }
    }
    result.cleanup_complete = result.variants.every(variant => variant.cleanup_complete)
    result.status = result.variants.length === (reportExpectation ? 1 : 2) && result.variants.every(variant => variant.status === 'passed') ? 'passed' : 'failed'
    freshJSON(path.join(caseDirectory, 'result.json'), result)
    cases.push(result)
  }
  const passed = cases.filter(item => item.status === 'passed').length
  const result = { schema_version: SCHEMA, name: NAME, status: passed === selectedCases.length ? 'passed' : 'failed',
    ...(reportExpectation ? { held_report_expectation: reportExpectation } : {}),
    ...(cellExpectation ? { interrupted_cell_expectation: cellExpectation } : {}),
    passed, failed: selectedCases.length - passed, ignored: 0, binary_sha256: hash(fs.readFileSync(binary)),
    catalog_sha256: hash(catalogBytes), rh_native_helper_policy: POLICY, cases,
    reasoning_policies: [{ rootEffort: 'ultra', helperEffort: 'ultra' }, { rootEffort: 'ultra', helperEffort: 'max' }],
    execution_scope: 'actual_native_parent_owned_helper_family_with_per_member_custody',
    external_model: false, account_accessed: false, mission_opened: false }
  freshJSON(args['--result'], result)
  process.stdout.write(JSON.stringify({ name: NAME, status: result.status, passed, failed: result.failed,
    result: args['--result'] }) + '\n')
  return result.status === 'passed' ? 0 : 1
}

for (const signal of ['SIGINT', 'SIGTERM']) {
  process.on(signal, () => {
    interrupted ??= signal
    const error = new Error(`fixture interrupted by ${signal}`)
    activeFixture?.requestMailbox.fail(error)
    activeFixture?.rpc?.mailbox.fail(error)
  })
}

main().then(code => { process.exitCode = code }, error => {
  process.stderr.write(`${error?.stack ?? error}\n`)
  process.exitCode = 1
})
