import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { readReleaseModelRuntimeProfile } from './config.js'

/** Installed-owner readback only. It neither opens scientific state nor runs Codex. */
export function modelRuntimeProfileMain(args: readonly string[], modulePath = fileURLToPath(import.meta.url)): unknown {
  if (args.length === 1 && ['--help', 'help', 'usage'].includes(args[0]!)) {
    return {
      command: 'node <installed-release>/systems/workstation_control/services/rh-mission-host/dist/model-runtime-profile.js',
      arguments: ['--release-root', '<exact immutable installed release root>'],
      output: 'JSON; exact profile, catalog and native receipt identities',
      effects: 'read-only local files; no Store, native process, provider, network or selection effects',
      qualification: 'mechanical installed-input validation, not model acceptance or authority to switch',
    }
  }
  if (args.length !== 2 || args[0] !== '--release-root' || !path.isAbsolute(args[1]!)) {
    throw new Error('Expected only --release-root <exact immutable installed release root>; use --help')
  }
  const ownRelease = path.resolve(path.dirname(modulePath), '..', '..', '..', '..', '..')
  if (args[1] !== ownRelease) throw new Error('Requested release root differs from this installed Host owner')
  return readReleaseModelRuntimeProfile(ownRelease)
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    process.stdout.write(`${JSON.stringify(modelRuntimeProfileMain(process.argv.slice(2)))}\n`)
  } catch (error) {
    process.stderr.write(`${JSON.stringify({ status: 'error', error: error instanceof Error ? error.message : 'Profile read failed' })}\n`)
    process.exitCode = 1
  }
}
