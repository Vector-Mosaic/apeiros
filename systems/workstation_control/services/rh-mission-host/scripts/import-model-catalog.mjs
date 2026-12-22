import { createHash } from 'node:crypto'
import { lstatSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import {
  PINNED_CODEX_CLI_VERSION, PINNED_MODEL, PINNED_MODEL_PROVIDER,
  PINNED_MODEL_CATALOG_RELATIVE_PATH, MODEL_RUNTIME_PROFILE_RELATIVE_PATH,
} from '../dist/config.js'

const PERSISTENT_REASONING_EFFORT = 'persistent'

const root = fileURLToPath(new URL('../../../../../', import.meta.url))
const help = 'Usage: node scripts/import-model-catalog.mjs --cache /absolute/path/to/models_cache.json\n' +
  'Read one model from the operator’s local cache and create the ignored assets directory.\n' +
  'The import does not sign in, start a model, or replace any file.\n'

const fail = message => { throw new Error(message) }

export function selectCatalog(source) {
  let cache
  try { cache = JSON.parse(source) } catch { fail('Model cache is not valid JSON') }
  if (!Array.isArray(cache?.models)) fail('Expected a models array')
  const matches = cache.models.filter(entry => entry?.slug === PINNED_MODEL)
  if (matches.length !== 1) fail('Expected exactly one ' + PINNED_MODEL + ' record')
  const model = matches[0]
  if (model.display_name === 'Apeiros offline model fixture') fail('Test fixtures cannot be imported')
  const levels = model.supported_reasoning_levels
  if (model.multi_agent_version !== 'v2' || model.multi_agent_reasoning_effort !== 'xhigh' ||
      model.tool_mode !== 'code_mode_only' || !Array.isArray(levels) ||
      !levels.every(level => typeof level?.effort === 'string' && typeof level?.description === 'string') ||
      ![model.default_reasoning_level, 'ultra', 'max', 'persistent', 'xhigh'].every(effort => levels.some(level => level.effort === effort))) {
    fail('The selected model does not advertise the required reasoning and tool policy')
  }
  if (model.minimal_client_version !== undefined) {
    const minimum = typeof model.minimal_client_version === 'string'
      ? /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/.exec(model.minimal_client_version)?.slice(1).map(Number)
      : undefined
    const pinned = PINNED_CODEX_CLI_VERSION.split('.').map(Number)
    const difference = minimum?.findIndex((part, index) => part !== pinned[index])
    if (!minimum || !minimum.every(Number.isSafeInteger) || (difference !== -1 && minimum[difference] > pinned[difference])) {
      fail('The selected model requires a different Codex version')
    }
  }
  const template = model.model_messages?.instructions_template
  const variables = model.model_messages?.instructions_variables
  const percent = model.effective_context_window_percent === undefined ? 95 : model.effective_context_window_percent
  if (typeof template !== 'string' || !template.trim() ||
      (model.base_instructions !== undefined && model.base_instructions !== template) ||
      (variables != null && (typeof variables !== 'object' || Array.isArray(variables) ||
        !Object.values(variables).every(value => value === ''))) ||
      !Number.isSafeInteger(model.context_window) || model.context_window <= 0 ||
      !Number.isSafeInteger(percent) || percent <= 0 || percent > 100 ||
      (model.auto_compact_token_limit != null &&
        (!Number.isSafeInteger(model.auto_compact_token_limit) || model.auto_compact_token_limit <= 0))) {
    fail('Missing or incompatible model instructions or context accounting')
  }
  // Import one complete record without forcing provider defaults, synthesizing
  // a capability or changing instructions. Refuse loss of numeric precision.
  const catalog = JSON.stringify({ models: [model] }, (_, value) => {
    if (typeof value === 'number' && (!Number.isFinite(value) ||
        (Number.isInteger(value) && !Number.isSafeInteger(value)))) fail('Unsafe number in model metadata')
    return value
  }, 2) + '\n'
  const profile = {
    schema_version: 'workstation_control.rh_model_runtime_profile.v2',
    provider: PINNED_MODEL_PROVIDER,
    model: PINNED_MODEL,
    reasoning_effort: PERSISTENT_REASONING_EFFORT,
    helper_reasoning_effort: PERSISTENT_REASONING_EFFORT,
    native_cli_version: PINNED_CODEX_CLI_VERSION,
    catalog_relative_path: PINNED_MODEL_CATALOG_RELATIVE_PATH,
    catalog_sha256: createHash('sha256').update(catalog).digest('hex'),
  }
  return { catalog, profile }
}

export function importCatalog(cachePath, repoRoot = root) {
  if (!path.isAbsolute(cachePath) || !lstatSync(cachePath).isFile() || path.basename(cachePath) !== 'models_cache.json') {
    fail('Supply the absolute path of a regular models_cache.json file')
  }
  const { catalog, profile } = selectCatalog(readFileSync(cachePath, 'utf8'))
  const destination = path.join(repoRoot, PINNED_MODEL_CATALOG_RELATIVE_PATH)
  const directory = path.dirname(destination)
  if (lstatSync(directory, { throwIfNoEntry: false })) fail('The assets directory already exists. Use a fresh checkout.')
  mkdirSync(directory, { mode: 0o700 })
  const options = { mode: 0o600, flag: 'wx' }
  writeFileSync(destination, catalog, options)
  writeFileSync(path.join(repoRoot, MODEL_RUNTIME_PROFILE_RELATIVE_PATH), JSON.stringify(profile, null, 2) + '\n', options)
  return { status: 'created', model: PINNED_MODEL, codex_version: PINNED_CODEX_CLI_VERSION, sha256: profile.catalog_sha256 }
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const args = process.argv.slice(2)
  if (args.length === 1 && ['--help', 'help', 'usage'].includes(args[0])) process.stdout.write(help)
  else if (args.length === 2 && args[0] === '--cache') {
    try { process.stdout.write(JSON.stringify(importCatalog(args[1])) + '\n') }
    catch (error) {
      // Keep cache contents and paths out of diagnostics.
      process.stderr.write((error.code ? 'Catalog import failed (' + error.code + ')' : error.message) + '\n')
      process.exitCode = 1
    }
  } else { process.stderr.write(help); process.exitCode = 2 }
}
