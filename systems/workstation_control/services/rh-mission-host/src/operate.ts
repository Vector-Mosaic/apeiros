import { randomUUID } from 'node:crypto'
import fs from 'node:fs'
import net from 'node:net'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { readMissionHostConfigFromEnvironment, type MissionHostConfig } from './config.js'
import { errorClassForLog, runMissionHostProcess, serializeErrorForLog } from './main.js'
import { resolveParticipantInstructions } from './participant-instructions.js'
import { BSD_PROJECT_ID, COLLATZ_PROJECT_ID, scientificProject } from './scientific-project.js'

const SUPPORTED_MISSIONS: Readonly<Record<string, string>> = {
  [BSD_PROJECT_ID]: 'mission.bsd.autonomous.1',
  [COLLATZ_PROJECT_ID]: 'mission.collatz.autonomous.1',
}

export const usage = [
  'node dist/operate.js --dry-run | start --allow-provider-requests | status | pause | resume <pause-id> | operation <id>',
  'Configure the dedicated Linux environment in README.md first.',
  '--dry-run validates the installed local files and reports readiness without contacting a provider or taking the lease.',
  'start can consume paid usage. Run it in the foreground. SIGTERM requests orderly closure.',
  'pause creates a durable operator hold. resume releases exactly the named hold and can resume paid work.',
  'status and operation use only the local owner socket. Check a prior operation ID after an ambiguous response.',
].join('\n') + '\n'

type Command = { operation: 'status' | 'pause' | 'resume' | 'operation'; input: Record<string, unknown> }
type Binding = { mission_id: string; release_sha: string; workspace_root: string }

export function parseOperatorCommand(args: string[]): Command | 'help' | 'check' | 'start' {
  const [verb, option] = args
  if (!args.length || (args.length === 1 && ['--help', 'help', 'usage'].includes(verb))) return 'help'
  if (args.length === 1 && verb === '--dry-run') return 'check'
  if (args.length === 2 && verb === 'start' && option === '--allow-provider-requests') return 'start'
  if (args.length === 1 && verb === 'status') return { operation: 'status', input: {} }
  if (args.length === 1 && verb === 'pause') return { operation: 'pause', input: { reason: 'operator', detail: 'Apeiros operator hold' } }
  if (args.length === 2 && /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/.test(option)) {
    if (verb === 'resume') return { operation: 'resume', input: { pause_operation_ids: [option] } }
    if (verb === 'operation') return { operation: 'operation', input: { operation_id: option } }
  }
  throw new Error(usage)
}

function controlBinding(env: NodeJS.ProcessEnv): { directory: string; binding: Binding } {
  const directory = env.RH_MISSION_HOST_RUNTIME_DIR, workspace = env.RH_MISSION_HOST_WORKSPACE_ROOT
  const release = env.RH_MISSION_HOST_RELEASE_COMMIT, mission = env.RH_MISSION_HOST_MISSION_ID
  const projectId = env.RH_MISSION_HOST_PROJECT_ID
  if (!projectId || SUPPORTED_MISSIONS[projectId] !== mission ||
      !release || !/^[a-f0-9]{40}$/.test(release) || !workspace || !path.isAbsolute(workspace) ||
      !directory || !path.isAbsolute(directory)) throw new Error('Configure the installed BSD or Collatz Mission binding in README.md')
  return { directory, binding: { mission_id: mission, release_sha: release, workspace_root: workspace } }
}

export async function requestControl(directory: string, binding: Binding, command: Command, id: string): Promise<Record<string, unknown>> {
  const filename = path.join(directory, 'mission-control.sock')
  if (Buffer.byteLength(filename) >= 108 || !path.isAbsolute(directory) || fs.realpathSync.native(directory) !== directory) {
    throw new Error('Invalid control socket path')
  }
  const parent = fs.lstatSync(directory), stat = fs.lstatSync(filename)
  if (!parent.isDirectory() || !stat.isSocket() || [parent, stat].some(s => s.uid !== process.geteuid?.() || (s.mode & 0o077))) {
    throw new Error('The operator endpoint must be a private socket inside a private runtime')
  }
  return await new Promise((resolve, reject) => {
    const socket = net.createConnection(filename)
    let response = ''
    socket.setEncoding('utf8')
    socket.once('error', reject)
    socket.once('connect', () => socket.write(JSON.stringify({ ...command, binding, operation_id: id }) + '\n'))
    socket.on('data', data => { response += data })
    socket.once('end', () => {
      try {
        const envelope = JSON.parse(response)
        if (typeof envelope?.error === 'string' && /^participant_[a-z_]+$/.test(envelope.error)) {
          reject(new Error(envelope.error))
        } else if (envelope?.result && typeof envelope.result === 'object' && !Array.isArray(envelope.result)) {
          resolve(envelope.result)
        } else reject(new Error('Missing control result'))
      } catch { reject(new Error('Unreadable control result')) }
    })
  })
}

function object(value: unknown): Record<string, unknown> {
  if (value && typeof value === 'object' && !Array.isArray(value)) return value as Record<string, unknown>
  throw new Error('Unexpected control response')
}

export function summarizeControl(command: Command, result: Record<string, unknown>, id: string) {
  if (command.operation === 'status') {
    const state = object(result.state), host = object(result.host)
    const executions = object(host.participants).executions
    const phases: Record<string, number> = Object.create(null)
    for (const row of Array.isArray(executions) ? executions : []) {
      const key = String(object(row).phase)
      phases[key] = (phases[key] ?? 0) + 1
    }
    if (!Array.isArray(state.pauses)) throw new Error('Unexpected pause inventory')
    return { initialized: host.initialized, closing: host.closing, close_failure: host.close_failure,
      phases, pauses: state.pauses.map(entry => {
        const pause = object(entry)
        return { reason: pause.reason, operation_id: pause.operation_id }
      }) }
  }
  if (command.operation === 'operation' && result.status === 'not_found') {
    return { operation_id: command.input.operation_id, state: 'not_found' }
  }
  const record = command.operation === 'operation' ? object(result.operation) : result
  return { operation_id: command.operation === 'operation' ? command.input.operation_id : id,
    state: record.state, status: record.result && object(record.result).status }
}

function localInputs(config: MissionHostConfig) {
  const subject = scientificProject(config.projectId)
  for (const role of ['role1', 'executive', 'researcher', 'helper', 'advisory', 'candidate_a1_reviewer',
    'admission_reviewer', 'admitter', 'closeout'] as const) resolveParticipantInstructions(config.repoRoot, role, config.projectId)
  for (const name of ['rh_role1', 'rh_investigation', 'rh_researcher', 'rh_helper', 'rh_historical', 'rh_restricted_review', 'fallback']) {
    const file = path.join(path.dirname(config.serviceEntrypointPath), 'agent-roles', subject.completeTarget, name + '.toml')
    const stat = fs.lstatSync(file)
    if (!stat.isFile() || stat.uid !== 0 || (stat.mode & 0o222) || stat.size === 0) throw new Error('Build and seal each role carrier')
  }
  const login = fs.lstatSync(path.join(config.codexHome, 'auth.json'), { throwIfNoEntry: false })
  const privateLoginFile = Boolean(login && login.isFile() && login.uid === process.geteuid?.() && login.nlink === 1 &&
    (login.mode & 0o077) === 0 && login.size > 0)
  fs.accessSync(config.pythonPath, fs.constants.X_OK)
  if (!path.isAbsolute(process.env.HOME ?? '')) throw new Error('Set a dedicated home for the unprivileged Host user')
  return {
    status: 'local_inputs_verified', release: config.releaseSha, mission_id: config.missionId,
    model: config.expectedModel, effort: config.reasoningEffort, codex_version: config.expectedCliVersion,
    private_login_file_present: privateLoginFile, lease_file_present: fs.existsSync(config.lockPath),
    model_access_checked: false, workspace_opened: false, sandbox_probed: false,
  }
}

async function main(args: string[]) {
  const action = parseOperatorCommand(args)
  if (action === 'help') { process.stdout.write(usage); return }
  const { directory, binding } = controlBinding(process.env)
  if (typeof action === 'object') {
    const id = randomUUID()
    if (action.operation === 'pause' || action.operation === 'resume') {
      process.stderr.write(JSON.stringify({ requesting: action.operation, operation_id: id }) + '\n')
    }
    const result = await requestControl(directory, binding, action, id)
    process.stdout.write(JSON.stringify(summarizeControl(action, result, id)) + '\n')
    return
  }
  const config = readMissionHostConfigFromEnvironment()
  const local = localInputs(config)
  if (action === 'check') { process.stdout.write(JSON.stringify(local) + '\n'); return }
  if (!local.private_login_file_present) throw new Error('Use Codex login with your dedicated file-backed home first')
  // No unrelated credentials, discovery paths or account settings enter native children.
  const keep = new Set(['HOME', 'CODEX_HOME', 'USER', 'LANG', 'LC_ALL', 'TZ',
    'RH_RESEARCH_DISCOVERY_SOCKET', 'RESEARCH_SHARED_LIBRARY_SOCKET',
    'RESEARCH_ARCHIVE_SOCKET', 'RESEARCH_ARCHIVE_TARGET_PROJECT_ID'])
  for (const key of Object.keys(process.env)) if (!keep.has(key)) delete process.env[key]
  process.env.PATH = '/usr/bin:/bin'
  process.umask(0o077)
  try { await runMissionHostProcess(process.env, { config, argv: [] }) }
  catch (error) {
    process.stderr.write(JSON.stringify({ status: 'error', error_class: errorClassForLog(error), error: serializeErrorForLog(error) }) + '\n')
    process.exitCode = 1
  }
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main(process.argv.slice(2)).catch(error => {
    process.stderr.write((error instanceof Error ? error.message : 'Host invocation failed') + '\n')
    process.exitCode = 1
  })
}
