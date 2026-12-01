/** Actual current Participant Host/Core/native image transport, not a model
 * understanding evaluation. Run only on staging with RH_RESEARCH_NATIVE_CODEX,
 * RH_RESEARCH_PAGE_IMAGE_CASE, RH_RESEARCH_DISCOVERY_SOCKET and a staging
 * RH_RESEARCH_NATIVE_FIXTURE_ROOT outside native temp roots or Git worktrees. The case JSON
 * contains selection/sourceId/sourceSha256/pageNumber/contextId/pngPath; its PNG
 * is an independently rendered exact page oracle, never supplied to the tool.
 */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs'
import http from 'node:http'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { CodexAppServerBoundary } from '../../../packages/codex-thread-core/dist/index.js'
import { PINNED_MODEL, PINNED_MODEL_PROVIDER, PINNED_REASONING_EFFORT, PINNED_CODEX_CLI_VERSION,
  PINNED_MODEL_CATALOG_RELATIVE_PATH, acquireRuntimeLock, type MissionHostConfig, type MissionModelProjection } from './config.js'
import { PythonMissionBridge, type JsonObject } from './mission-bridge.js'
import { createParticipantRuntime, type ParticipantRuntime } from './participant-runtime.js'

const SOURCE_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../../../..')
const object = (value: unknown): Record<string, any> => {
  assert.ok(value !== null && typeof value === 'object' && !Array.isArray(value))
  return value as Record<string, any>
}
const projection = (value: unknown): MissionModelProjection => {
  const p = object(value)
  return { inputSchema: p.input_schema, semanticRequestSchemaVersion: p.semantic_request_schema_version,
    usageIndex: p.usage.index, operationGuides: p.usage.operation_guides }
}
const requiredPath = (name: string) => {
  const p = process.env[name]
  assert.ok(p && path.isAbsolute(p))
  assert.equal(fs.realpathSync(p), p)
  return p
}

/** Only structured owner codes and genuine code frames survive a failure.
 * Native/provider text, scientific bodies and stderr never enter receipts. */
function errorReceipt(error: unknown): JsonObject[] {
  const pending: unknown[] = [error], seen = new Set<Error>(), result: JsonObject[] = []
  while (pending.length && result.length < 8) {
    const item = pending.shift()
    if (!(item instanceof Error) || seen.has(item)) continue
    seen.add(item)
    const value = item as Error & { ownerErrors?: unknown[]; jsonRpcMethod?: unknown; jsonRpcCode?: unknown }
    const frames = (item.stack ?? '').split('\n').flatMap(line => {
      const m = /\/(participant-[a-z.-]+|boundary|mission-bridge|config)\.[jt]s:(\d+):(\d+)/.exec(line)
      return m ? [`${m[1]}:${m[2]}:${m[3]}`] : []
    }).slice(0, 8)
    const hostAction = /^RH Mission owner rejected host action ([a-z_]+)$/.exec(item.message)?.[1] ?? null
    const ownerCodes = Array.isArray(value.ownerErrors) ? value.ownerErrors.flatMap(entry => {
      if (entry === null || typeof entry !== 'object' || Array.isArray(entry)) return []
      return ['code', 'reason_code'].flatMap(key => {
        const code = (entry as Record<string, unknown>)[key]
        const message = (entry as Record<string, unknown>).message
        return typeof code === 'string' && /^[a-z][a-z0-9_]{0,127}$/.test(code) ? [{ field: key, code,
          message_bytes: typeof message === 'string' ? Buffer.byteLength(message) : null,
          message_sha256: typeof message === 'string' ? createHash('sha256').update(message).digest('hex') : null }] : []
      })
    }) : []
    result.push({ category: item.name, frames, host_action: hostAction, owner_codes: ownerCodes,
      rpc_method: typeof value.jsonRpcMethod === 'string' && /^[a-zA-Z0-9_/]+$/.test(value.jsonRpcMethod) ? value.jsonRpcMethod : null,
      rpc_code: typeof value.jsonRpcCode === 'number' && Number.isSafeInteger(value.jsonRpcCode) ? value.jsonRpcCode : null,
      message_bytes: Buffer.byteLength(item.message), message_sha256: createHash('sha256').update(item.message).digest('hex') })
    if (item.cause !== undefined) pending.push(item.cause)
    if (item instanceof AggregateError) pending.push(...item.errors.slice(0, 4))
  }
  return result
}

test('current participant delivers exact original page through native and code mode', {
  skip: process.env.RH_RESEARCH_NATIVE_CODEX ? false : 'requires the closed staging native research selectors',
  timeout: 120_000,
}, async t => {
  let phase = 'setup'
  let root: string | null = null
  let runtime: ParticipantRuntime | null = null
  let bridge: PythonMissionBridge | null = null
  let server: http.Server | null = null
  let runtimeLock: Awaited<ReturnType<typeof acquireRuntimeLock>> | null = null
  let running: Promise<unknown> | null = null
  let failure: unknown = null
  let priorHome = process.env.CODEX_HOME
  const controller = new AbortController()
  let directReceipt: JsonObject | null = null
  let codeModeReceipt: JsonObject | null = null
  let requests = 0
  let nativeClosed = 0
  let passed = false
  let stopPromise: Promise<void> | null = null
  let requestStop = () => { controller.abort('fixture stopping before runtime') }
  const receipt = (value: unknown) => process.stdout.write(`${JSON.stringify({ native_research_fixture: value })}\n`)
  try {
    assert.equal(process.platform, 'linux')
    for (const key of ['OPENAI_API_KEY', 'CODEX_API_KEY', 'OPENAI_ACCESS_TOKEN']) assert.equal(Boolean(process.env[key]), false)
    const native = requiredPath('RH_RESEARCH_NATIVE_CODEX')
    assert.ok(fs.statSync(path.join(path.dirname(native), 'codex-code-mode-host')).isFile())
    requiredPath('RH_RESEARCH_DISCOVERY_SOCKET')
    const page = object(JSON.parse(fs.readFileSync(requiredPath('RH_RESEARCH_PAGE_IMAGE_CASE'), 'utf8')))
    assert.equal(page.selection.mode, 'source_read')
    assert.equal(page.selection.representation, 'page_image')
    assert.equal(page.selection.page_number, page.pageNumber)
    const png = fs.readFileSync(page.pngPath)
    assert.ok(png.subarray(0, 8).equals(Buffer.from([137, 80, 78, 71, 13, 10, 26, 10])))
    root = fs.mkdtempSync(path.join(requiredPath('RH_RESEARCH_NATIVE_FIXTURE_ROOT'), 'rh-native-research-'))
    const runtimeDir = path.join(root, 'runtime'), goalsRoot = path.join(root, 'goals'), codexHome = path.join(root, 'codex-home')
    for (const directory of [runtimeDir, goalsRoot, codexHome]) fs.mkdirSync(directory, { mode: 0o700 })
    const missionWorkspaceRoot = path.join(root, 'mission')
    const projectId = 'project.rh.native_research', missionId = `mission.image.${randomUUID()}`, releaseSha = 'a'.repeat(40)
    phase = 'seed'
    const seeded = spawnSync('/usr/bin/python3', [path.join(SOURCE_ROOT, 'systems/workstation_control/services/rh-mission-host/fixtures/native_research_delivery.py'),
      SOURCE_ROOT, missionWorkspaceRoot, projectId, missionId, releaseSha, PINNED_MODEL,
      PINNED_REASONING_EFFORT, PINNED_REASONING_EFFORT], {
      cwd: SOURCE_ROOT, encoding: 'utf8', maxBuffer: 4 * 1024 * 1024,
      env: { PATH: '/usr/bin:/bin', PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1' },
    })
    if (seeded.status !== 0) {
      // The seed emits only an exception category and candidate source frame.
      const detail = object(JSON.parse(seeded.stderr))
      t.diagnostic(JSON.stringify({ seed_failure: detail }))
      throw new Error('participant research fixture seed failed')
    }
    const seededValue = object(JSON.parse(seeded.stdout)), p = object(seededValue.projection)
    assert.equal(seededValue.schema_version, 13)
    const projectionPath = path.join(root, 'model-projection.json')
    fs.writeFileSync(projectionPath, JSON.stringify(p), { mode: 0o600 })
    const config: MissionHostConfig = {
      repoRoot: SOURCE_ROOT, releaseSha, serviceEntrypointPath: fileURLToPath(new URL('./main.js', import.meta.url)),
      missionWorkspaceRoot, goalsRoot, runtimeDir, codexHome, statePath: path.join(runtimeDir, 'unused-legacy-state.json'),
      lockPath: path.join(runtimeDir, 'runtime.lock'), pythonPath: '/usr/bin/python3', codexCliPath: native,
      modelCatalogPath: path.join(SOURCE_ROOT, PINNED_MODEL_CATALOG_RELATIVE_PATH),
      missionScriptPath: path.join(SOURCE_ROOT, 'scripts/tools/rh_mission.py'), missionModelProjectionPath: projectionPath,
      missionModelProjection: projection(p.root_tool.model_projection), closeoutMissionModelProjection: projection(p.closeout_root_tool.model_projection),
      researchReadRequestSchema: p.research_read_tool.request_schema,
      candidateA1ReviewGrantInputSchema: p.candidate_a1_review_tool.grant_input_schema,
      candidateA1ReviewRequestSchema: p.candidate_a1_review_tool.request_schema,
      admissionCaseInputSchema: p.admission_tool.case_input_schema, admissionGrantInputSchema: p.admission_tool.grant_input_schema,
      participantAdmissionCaseInputSchema: p.admission_tool.participant_case_input_schema,
      admissionRequestSchema: p.admission_tool.request_schema,
      projectId, missionId, pollIntervalMs: 20, permissionProfileId: 'isolated-native-research-fixture', trustedMcpServerIds: [], trustedAppIds: [],
      expectedCliVersion: PINNED_CODEX_CLI_VERSION, expectedModelProvider: PINNED_MODEL_PROVIDER, expectedModel: PINNED_MODEL,
      reasoningEffort: PINNED_REASONING_EFFORT, observationLimits: { diskReserveBytes: 0, flushMilliseconds: 20 },
    }
    const operation = { operation: 'retrieve', input: page.selection }
    const stopId = randomUUID()
    requestStop = () => {
      if (runtime === null) { controller.abort('fixture stopping before runtime'); return }
      stopPromise ??= runtime.control.execute({ operation_id: stopId, operation: 'pause',
        binding: { mission_id: missionId, release_sha: releaseSha, workspace_root: missionWorkspaceRoot },
        input: { reason: 'operator', detail: 'Bounded native image transport fixture is stopping.' },
      }).then(() => { controller.abort('fixture operator pause recorded') })
      void stopPromise.catch(error => { failure ??= error; controller.abort('fixture pause failed') })
    }
    server = http.createServer((request, response) => {
      void (async () => {
        phase = 'provider_request'
        assert.equal(request.method, 'POST'); assert.equal(request.url, '/v1/responses')
        assert.equal(request.headers.authorization, undefined)
        const chunks: Buffer[] = []; let size = 0
        for await (const chunk of request) { size += chunk.length; assert.ok(size < 8 * 1024 * 1024); chunks.push(Buffer.from(chunk)) }
        const body = object(JSON.parse(Buffer.concat(chunks).toString('utf8')))
        assert.equal(body.model, PINNED_MODEL)
        assert.ok(++requests <= 3, 'unexpected additional inference')
        receipt({ phase: 'provider_request', ordinal: requests })
        let item: JsonObject
        if (requests === 1) {
          const tools = body.input.filter((entry: any) => entry.type === 'additional_tools').flatMap((entry: any) => entry.tools ?? [])
          assert.equal(tools.find((tool: any) => tool.name === 'functions')?.tools.find((tool: any) => tool.name === 'exec')?.type, 'custom')
          item = { type: 'function_call', call_id: 'exact-original-page', name: 'rh_mission', arguments: JSON.stringify(operation) }
        } else if (requests === 2) {
          phase = 'direct_image'
          const output = body.input.find((entry: any) => entry.type === 'function_call_output' && entry.call_id === 'exact-original-page')?.output
          receipt({ phase, output_type: typeof output, content_types: Array.isArray(output) ? output.map((entry: any) => entry.type) : null })
          assert.ok(Array.isArray(output), 'native page result must contain typed content')
          const images = output.filter((entry: any) => entry.type === 'input_image')
          assert.equal(images.length, 1)
          assert.equal(images[0].image_url, `data:image/png;base64,${png.toString('base64')}`)
          const texts = output.filter((entry: any) => entry.type === 'input_text').map((entry: any) => JSON.parse(entry.text))
          const metadata = texts.find((entry: any) => entry.page_image)?.page_image
          assert.equal(metadata?.source_id, page.sourceId); assert.equal(metadata?.source_sha256, page.sourceSha256)
          assert.equal(metadata?.page_number, page.pageNumber); assert.equal(metadata?.context_id, page.contextId)
          assert.equal(metadata?.sha256, createHash('sha256').update(png).digest('hex'))
          assert.equal(metadata?.bytes, png.length); assert.equal(metadata?.data_base64, undefined)
          directReceipt = { ...metadata, native_type: 'input_image', exact_render_bytes: true }
          receipt({ phase: 'direct_image_passed', page: directReceipt })
          // The pinned native tools/src/tool_output.rs joins dynamic content
          // items with newlines. This exact selected-page response consists of
          // metadata JSON, attribution JSON, then the image data URI. Neither
          // nested research JSON nor arbitrary text is interpreted as an image.
          item = { type: 'custom_tool_call', call_id: 'page-code-mode-image', name: 'exec', input:
            `const value = await tools.rh_mission(${JSON.stringify(operation)});\n`
            + 'if(typeof value!=="string") throw new Error("Unexpected native dynamic result type");\n'
            + 'const parts=value.split("\\n"); if(parts.length!==3) throw new Error("Exact page result requires three content items");\n'
            + 'const metadata=JSON.parse(parts[0]), caption=JSON.parse(parts[1]);\n'
            + 'if(metadata.schema_version!=="mathematical_research.mission_semantic_result.v1" || metadata.operation!=="retrieve" || metadata.status!=="completed"'
            + ' || metadata.page_images?.schema_version!=="mathematical_research.page_images.v1" || metadata.page_images.items.length!==1'
            + ' || !caption.page_image || caption.page_image.mime_type!=="image/png"'
            + ' || caption.page_image.sha256!==metadata.page_images.items[0].sha256'
            + ' || !/^data:image\\/png;base64,[A-Za-z0-9+/]+={0,2}$/.test(parts[2])) throw new Error("Unqualified exact page content");\n'
            + 'text(parts[0]); text(parts[1]); image(parts[2], "original");' }
        } else {
          phase = 'code_mode_image'
          const output = body.input.find((entry: any) => entry.type === 'custom_tool_call_output' && entry.call_id === 'page-code-mode-image')?.output
          assert.ok(Array.isArray(output), 'code-mode image output must contain typed content')
          const images = output.filter((entry: any) => entry.type === 'input_image')
          assert.equal(images.length, 1)
          assert.equal(images[0].image_url, `data:image/png;base64,${png.toString('base64')}`)
          // Responses Lite strips the compatibility detail hint in the native
          // transport. The exact image bytes above establish fidelity.
          const documents = output.filter((entry: any) => entry.type === 'input_text')
            .flatMap((entry: any) => String(entry.text).split('\n')).flatMap((line: string) => {
              try { return [JSON.parse(line)] } catch { return [] }
            })
          const metadata = documents.find((entry: any) => entry.page_image)?.page_image
          assert.equal(metadata?.source_id, page.sourceId); assert.equal(metadata?.source_sha256, page.sourceSha256)
          assert.equal(metadata?.page_number, page.pageNumber); assert.equal(metadata?.context_id, page.contextId)
          assert.equal(metadata?.sha256, createHash('sha256').update(png).digest('hex'))
          assert.equal(metadata?.bytes, png.length)
          assert.ok(documents.some((entry: any) => entry.schema_version === 'mathematical_research.mission_semantic_result.v1'
            && entry.page_images?.items[0]?.sha256 === metadata.sha256))
          codeModeReceipt = { ...metadata, native_type: 'input_image', exact_render_bytes: true,
            native_dynamic_result: 'newline_joined_content_items', image_helper: 'image(dataUri, original)',
            provider_detail: images[0].detail ?? null }
          receipt({ phase: 'code_mode_image_passed', page: codeModeReceipt })
          requestStop()
          item = { type: 'message', id: 'image-probe-final', role: 'assistant', content: [{ type: 'output_text', text: 'The bounded transport probe is complete; await operator custody.' }] }
        }
        const events = [{ type: 'response.created', response: { id: `page-${requests}` } },
          { type: 'response.output_item.done', item }, { type: 'response.completed', response: { id: `page-${requests}`, usage: {
            input_tokens: 0, input_tokens_details: null, output_tokens: 0, output_tokens_details: null, total_tokens: 0 } } }]
        const payload = events.map(event => `event: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`).join('')
        response.writeHead(200, { 'Content-Type': 'text/event-stream', 'Content-Length': Buffer.byteLength(payload) }); response.end(payload)
      })().catch(error => { failure ??= error; receipt({ phase, errors: errorReceipt(error) }); requestStop(); if (!response.headersSent) response.writeHead(500, { 'Content-Length': 0 }); response.end() })
    })
    server.on('upgrade', (request, socket) => {
      if (request.url !== '/v1/responses' || request.headers.authorization !== undefined) {
        failure ??= new Error('unexpected native WebSocket setup'); requestStop()
      }
      socket.end('HTTP/1.1 426 Upgrade Required\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
    })
    await new Promise<void>((resolve, reject) => { server!.once('error', reject); server!.listen(0, '127.0.0.1', resolve) })
    const address = server.address(); assert.ok(address && typeof address !== 'string')
    fs.writeFileSync(path.join(codexHome, 'config.toml'), [`model = "${PINNED_MODEL}"`, 'model_provider = "openai"',
      'cli_auth_credentials_store = "file"', 'project_root_markers = []', `openai_base_url = "http://127.0.0.1:${address.port}/v1"`, ''].join('\n'), { flag: 'wx', mode: 0o600 })
    assert.equal(fs.existsSync(path.join(codexHome, 'auth.json')), false)
    process.env.CODEX_HOME = codexHome
    phase = 'participant_initialize'
    runtimeLock = await acquireRuntimeLock(config.lockPath, config.releaseSha)
    bridge = new PythonMissionBridge(config)
    const readOrganization = bridge.readOrganization.bind(bridge)
    bridge.readOrganization = async (...args) => {
      try { return await readOrganization(...args) }
      catch (error) {
        // Before the first provider request this fresh fixture has only its
        // synthetic genesis/organization. Retain the bounded validation reason
        // here; a broad invalid_invocation code cannot diagnose the owner.
        const owner = error as { ownerErrors?: unknown[] }
        const preProvider = requests === 0 && Array.isArray(owner.ownerErrors)
          ? owner.ownerErrors.slice(0, 4).flatMap(entry => {
            if (entry === null || typeof entry !== 'object' || Array.isArray(entry)) return []
            const value = entry as Record<string, unknown>
            return typeof value.code === 'string' && typeof value.message === 'string'
              ? [{ code: value.code, message: value.message.slice(0, 1024) }] : []
          }) : null
        receipt({ phase: 'organization_read_failed', mode: args[0].mode, errors: errorReceipt(error),
          pre_provider_synthetic_validation: preProvider })
        throw error
      }
    }
    runtime = await createParticipantRuntime(config, bridge, { create(workspace, callbacks) {
      const boundary = new CodexAppServerBoundary(native, workspace, {
        restartOnUnexpectedExit: false,
        goalPolicy: { permissionProfileId: config.permissionProfileId, expectedCliVersion: config.expectedCliVersion,
          expectedModelProvider: config.expectedModelProvider, expectedModel: config.expectedModel,
          reasoningEffort: config.reasoningEffort, modelCatalogPath: config.modelCatalogPath,
          appServerCwd: config.runtimeDir, protectedRoot: config.codexHome, readOnlyRoots: [config.repoRoot], networkAccess: false },
        trustedMcpServerIds: [], trustedAppIds: [], dynamicToolHandler: callbacks.onDynamicToolCall,
        isIndependentDynamicToolRead: callbacks.isIndependentDynamicToolRead,
        onGoalEpochDiagnostic: callbacks.onGoalEpochDiagnostic,
        onExecutionObservation: event => { if (event.source_method === 'core/native_process/close') nativeClosed++; return callbacks.onExecutionObservation(event) },
        onNativeMaterialObserved: callbacks.onNativeMaterialObserved, onGoalTermination: callbacks.onGoalTermination,
        prepareManagedHelperTool: callbacks.prepareManagedHelperTool,
        onMissionFence: callbacks.onMissionFence, onManagedParticipantIdentityMaterialized: callbacks.onManagedParticipantIdentityMaterialized,
        onManagedParticipantBeforeRelease: callbacks.onManagedParticipantBeforeRelease,
        mayReleaseManagedParticipant: callbacks.mayReleaseManagedParticipant,
        onParticipantInputOpportunity: callbacks.onParticipantInputOpportunity,
      })
      const start = boundary.startManagedParticipant.bind(boundary)
      boundary.startManagedParticipant = async (...args) => {
        try { return await start(...args) }
        catch (error) { receipt({ phase: 'native_start_failed', errors: errorReceipt(error) }); throw error }
      }
      return boundary
    } })
    receipt({ phase: 'participant_initialized', schema_version: 13 })
    phase = 'participant_run'
    const timeout = setTimeout(() => { failure ??= new Error('bounded native image fixture did not settle'); requestStop() }, 60_000)
    try { running = runtime.host.run(controller.signal); await running }
    finally { clearTimeout(timeout) }
    if (failure) throw failure
    assert.ok(directReceipt && codeModeReceipt)
    phase = 'participant_close'
    await runtime.close(); runtime = null; bridge = null
    assert.equal(nativeClosed, 1)
    t.diagnostic(JSON.stringify({ native_research_delivery: { status: 'passed', schema_version: 13,
      actual_participant_host_core_native: true, direct_image: directReceipt, code_mode_image: codeModeReceipt,
      code_mode_image_delivery_qualified: true, requests, physically_closed_native: nativeClosed,
      provider: 'credentialless_private_loopback', model_understanding_evaluated: false, production_accessed: false } }))
    passed = true
  } catch (error) {
    const selected = failure ?? error
    receipt({ phase, errors: errorReceipt(selected), direct_image: directReceipt, code_mode_image: codeModeReceipt,
      provider_requests: requests, retained_failed_fixture: root })
    throw new Error('Current participant research transport failed; see closed phase and frames')
  } finally {
    if (runtime) requestStop()
    await stopPromise
    controller.abort('fixture closing')
    if (running) await running.catch(() => undefined)
    try { await runtime?.close() }
    catch (error) { receipt({ phase: 'cleanup_owner_refused', errors: errorReceipt(error), retained_failed_fixture: root }); throw error }
    await bridge?.close()
    await runtimeLock?.release()
    if (priorHome === undefined) delete process.env.CODEX_HOME; else process.env.CODEX_HOME = priorHome
    if (server) { server.closeAllConnections(); await new Promise<void>(resolve => server!.close(() => resolve())) }
    if (root && passed) await fs.promises.rm(root, { recursive: true, force: true })
    else if (root) t.diagnostic(JSON.stringify({ retained_failed_fixture: root }))
  }
})
