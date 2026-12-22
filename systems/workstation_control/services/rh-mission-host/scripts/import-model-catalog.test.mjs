import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { lstatSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import { PINNED_MODEL_CATALOG_RELATIVE_PATH, MODEL_RUNTIME_PROFILE_RELATIVE_PATH } from '../dist/config.js'
import { importCatalog, selectCatalog } from './import-model-catalog.mjs'

const fixture = readFileSync(new URL('../test-fixtures/codex-model-catalog.0.177.4.json', import.meta.url), 'utf8')
function record() {
  return { ...JSON.parse(fixture).models[0], display_name: 'Simulated operator record' }
}

test('imports only the selected model, preserves policy fields, pins exact bytes and refuses replacement', t => {
  const root = mkdtempSync(path.join(os.tmpdir(), 'catalog-'))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  const output = path.join(root, PINNED_MODEL_CATALOG_RELATIVE_PATH)
  mkdirSync(path.dirname(path.dirname(output)), { recursive: true })
  const source = path.join(root, 'models_cache.json')
  const selected = record()
  selected.model_messages.extra_policy = { test: 'keep' }
  writeFileSync(source, JSON.stringify({ models: [{ slug: 'unused' }, selected], ignored: 'elsewhere' }))
  const result = importCatalog(source, root)
  const catalog = readFileSync(output, 'utf8')
  const profile = JSON.parse(readFileSync(path.join(root, MODEL_RUNTIME_PROFILE_RELATIVE_PATH), 'utf8'))
  assert.deepEqual(JSON.parse(catalog), { models: [selected] })
  assert.equal(profile.catalog_sha256, createHash('sha256').update(catalog).digest('hex'))
  assert.equal(result.sha256, profile.catalog_sha256)
  assert.equal(profile.model, selected.slug)
  assert.equal(profile.reasoning_effort, 'persistent')
  assert.equal(profile.helper_reasoning_effort, 'persistent')
  assert.equal(lstatSync(output).mode & 0o077, 0)
  assert.throws(() => importCatalog(source, root), /already exists/)
  assert.equal(readFileSync(output, 'utf8'), catalog)
})

test('refuses the public synthetic catalog, malformed records, absent policies and unrepresentable numbers', () => {
  assert.throws(() => selectCatalog(fixture), /fixtures/)
  assert.throws(() => selectCatalog('malformed private content'), /not valid JSON/)
  for (const models of [[], [record(), record()], [{ ...record(), multi_agent_reasoning_effort: null }],
    [{ ...record(), minimal_client_version: '9.0.0' }], [{ ...record(), model_messages: null }],
    [{ ...record(), context_window: 0 }], [{ ...record(), tool_mode: 'other' }],
    [{ ...record(), unknown_number: 2 ** 62 }], [{ ...record(), supported_reasoning_levels: [] }]]) {
    assert.throws(() => selectCatalog(JSON.stringify({ models })))
  }
})
