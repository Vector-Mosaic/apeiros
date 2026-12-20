import { spawnSync } from 'node:child_process'
import { readdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const mode = process.argv[2]
if (process.argv.length !== 3 || !['unit', 'host'].includes(mode)) {
  throw new Error('Usage: test.mjs unit | host')
}
if (mode === 'host' && process.platform !== 'linux') {
  throw new Error('Host integration uses Linux private sockets and the native research index')
}
const roots = ['../dist/', '../../../packages/codex-remote-core/dist/', '../../../packages/codex-thread-core/dist/',
  '../../../packages/antigravity-acp-core/dist/', './']
const tests = roots.flatMap(root => {
  const dir = new URL(root, import.meta.url)
  return readdirSync(dir).filter(name => /\.test\.m?js$/.test(name))
    .filter(name => ['participant-process.test.js', 'config.test.js'].includes(name) === (mode === 'host'))
    .map(name => fileURLToPath(new URL(name, dir)))
})
if (!tests.length) throw new Error('No built tests selected. Run pnpm build first.')
const env = { PATH: process.env.PATH, LANG: process.env.LANG, TMPDIR: process.env.TMPDIR }
if (mode === 'host') {
  for (const key of ['RH_NATIVE_INDEX_LIBRARY', 'RH_NATIVE_INDEX_SHA256', 'RH_MISSION_HOST_PYTHON_PATH']) {
    if (process.env[key]) env[key] = process.env[key]
  }
}
const child = spawnSync(process.execPath, ['--test', ...tests], { env, stdio: 'inherit' })
if (child.error) throw child.error
process.exitCode = child.status ?? 1
