/** Exact stopped guest readback through the existing Host lease and Python
 * quiescence owner. This neither stops the service nor opens a scientific writer.
 * Native startup exclusion, unit/cgroup exit and other jobs belong to the guest
 * lifecycle caller. No legacy/absent proof becomes an achieved participant stop.
 */
import fs from 'node:fs'
import path from 'node:path'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { acquireRuntimeLock } from './config.js'

interface Options { bindingFile: string; configRoot: string; lockPath: string; pythonExecutable: string }

async function protectedBinding(filename: string): Promise<{ raw: Buffer; release: string }> {
  if (!path.isAbsolute(filename)) throw new Error('guest_binding_path_invalid')
  let current = filename
  while (true) {
    const stat = await fs.promises.lstat(current)
    if (stat.isSymbolicLink() || stat.uid !== 0 || (stat.mode & 0o022) !== 0
      || (current === filename ? !stat.isFile() || stat.nlink !== 1 || stat.size > 1024 * 1024 : !stat.isDirectory())) {
      throw new Error('guest_binding_custody_invalid')
    }
    const parent = path.dirname(current)
    if (parent === current) break
    current = parent
  }
  const raw = await fs.promises.readFile(filename)
  const binding = JSON.parse(raw.toString('utf8')) as Record<string, unknown>
  if (typeof binding.release_sha !== 'string' || !/^[0-9a-f]{40}$/.test(binding.release_sha)) throw new Error('guest_release_invalid')
  return { raw, release: binding.release_sha }
}

function processStartTicks(): string {
  const stat = fs.readFileSync(`/proc/${process.pid}/stat`, 'utf8')
  const value = stat.slice(stat.lastIndexOf(')') + 2).trim().split(/\s+/)[19]
  if (!value || !/^[0-9]+$/.test(value) || value === '0') throw new Error('guest_lease_process_unavailable')
  return value
}

export async function readStoppedGuestQuiescence(options: Options, parentSignal?: AbortSignal): Promise<Record<string, unknown>> {
  const signal = parentSignal ? AbortSignal.any([parentSignal, AbortSignal.timeout(1500)]) : AbortSignal.timeout(1500)
  const checkDeadline = () => { if (signal.aborted) throw new Error('guest_quiescence_read_deadline') }
  if (process.platform !== 'linux' || !process.geteuid || process.geteuid() === 0
    || Object.values(options).some(value => !path.isAbsolute(value) || value.includes('\0'))) {
    throw new Error('guest_service_principal_required')
  }
  const before = await protectedBinding(options.bindingFile)
  checkDeadline()
  const releaseRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../../../..')
  if (path.basename(releaseRoot) !== before.release || fs.realpathSync.native(releaseRoot) !== releaseRoot) {
    throw new Error('guest_installed_release_changed')
  }
  // A stale native lease needs its existing owner's reconciliation. This small
  // read does not archive it implicitly through acquireRuntimeLock's recovery.
  try { await fs.promises.lstat(options.lockPath); throw new Error('guest_runtime_lease_present') }
  catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error }
  const lock = await acquireRuntimeLock(options.lockPath, before.release)
  try {
    checkDeadline()
    const source = path.join(releaseRoot, 'systems/workstation_control/ops/rh_participant_control.py')
    const output = await new Promise<Buffer>((resolve, reject) => {
      const child = spawn(options.pythonExecutable, ['-I', '-B', source, 'stopped-guest-quiescence',
        '--binding-file', options.bindingFile, '--config-root', options.configRoot, '--lock-path', options.lockPath,
        '--lease-pid', String(process.pid), '--lease-start-ticks', processStartTicks(), '--lease-uid', String(process.geteuid!())],
      { stdio: ['ignore', 'pipe', 'pipe'], env: { PATH: '/usr/bin:/bin', LANG: 'C.UTF-8', LC_ALL: 'C.UTF-8' } })
      // This is only our fixed read-only metadata child, never a Mission or
      // calculation. Collect its exit before releasing the genuine Host lease.
      const cancelRead = () => { child.kill('SIGKILL') }
      signal.addEventListener('abort', cancelRead, { once: true })
      if (signal.aborted) cancelRead()
      const chunks: Buffer[] = []
      let length = 0, overflow = false
      child.stdout.on('data', (data: Buffer) => {
        length += data.length
        if (length <= 1024 * 1024) chunks.push(data)
        else overflow = true
      })
      // Keep the native pipe drained; diagnostics carry only a safe error code
      // to the lifecycle caller, never private scientific bodies or raw paths.
      child.stderr.on('data', () => undefined)
      child.on('error', error => { signal.removeEventListener('abort', cancelRead); reject(error) })
      child.on('close', code => {
        signal.removeEventListener('abort', cancelRead)
        if (code !== 0 || overflow || signal.aborted) reject(new Error('guest_quiescence_owner_refused'))
        else resolve(Buffer.concat(chunks))
      })
    })
    const result = JSON.parse(output.toString('utf8')) as Record<string, unknown>
    checkDeadline()
    const data = result.data as Record<string, unknown> | undefined
    if (result.status !== 'ok' || data?.schema !== 'workstation_control.rh_guest_mission_quiescence.v1'
      || data.status !== 'quiescent' || data.runtime_lease_pid !== process.pid
      || !before.raw.equals((await protectedBinding(options.bindingFile)).raw)) throw new Error('guest_quiescence_binding_changed')
    return result
  } finally { await lock.release() }
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const parent = new AbortController()
  const interrupted = () => parent.abort()
  process.once('SIGTERM', interrupted)
  process.once('SIGINT', interrupted)
  void (async () => {
    const values = new Map<string, string>()
    const args = process.argv.slice(2)
    const names = ['--binding-file', '--config-root', '--lock-path', '--python-executable']
    if (args.length !== names.length * 2) throw new Error('guest_arguments_invalid')
    for (let index = 0; index < args.length; index += 2) {
      if (!names.includes(args[index]!) || values.has(args[index]!)) throw new Error('guest_arguments_invalid')
      values.set(args[index]!, args[index + 1]!)
    }
    process.stdout.write(JSON.stringify(await readStoppedGuestQuiescence({ bindingFile: values.get('--binding-file')!,
      configRoot: values.get('--config-root')!, lockPath: values.get('--lock-path')!,
      pythonExecutable: values.get('--python-executable')! }, parent.signal)) + '\n')
  })().catch(() => { process.stdout.write(JSON.stringify({ status: 'blocked', error: { code: 'guest_mission_quiescence_unavailable' } }) + '\n'); process.exitCode = 2 })
    .finally(() => { process.removeListener('SIGTERM', interrupted); process.removeListener('SIGINT', interrupted) })
}
