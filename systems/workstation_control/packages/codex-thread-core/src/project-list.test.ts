import assert from 'node:assert/strict'
import test from 'node:test'
import { CodexAppServerBoundary } from './boundary.js'

class ProjectBoundary extends CodexAppServerBoundary {
  readonly calls: Array<{ method: string; params: any }> = []
  constructor(private readonly pages: any[]) { super('/unused-fixture', '/unused-workspace') }
  protected override async ensureReady(): Promise<void> {}
  protected override async request(method: string, params: any): Promise<any> {
    this.calls.push({ method, params })
    assert.equal(method, 'project/list')
    // The real boundary resolves the JSON-RPC response envelope. Native project
    // pages live inside result, just like the other App Server observations.
    return { id: `request-${this.calls.length}`, result: this.pages.shift() }
  }
}
const project = { id: 'native-project', name: 'Repository', roots: [{ path: '/repo' }], metadata: { unrelated: 'not projected' } }

test('native project observation collects pages and retains only canonical selection metadata', async () => {
  const b = new ProjectBoundary([{ data: [], nextCursor: 'second' }, { data: [project], nextCursor: null }])
  assert.deepEqual(await b.listProjects(), [{ id: project.id, name: project.name, roots: project.roots }])
  assert.deepEqual(b.calls, [{ method: 'project/list', params: { limit: 100 } }, { method: 'project/list', params: { limit: 100, cursor: 'second' } }])
})

test('native project observation refuses malformed, duplicate and stalled pages', async () => {
  for (const pages of [
    [{ unexpected: [] }],
    [{ data: [], nextCursor: 123 }],
    [{ data: [{ ...project, roots: [{ path: 12 }] }] }],
    [{ data: [project], nextCursor: 'next' }, { data: [project] }],
    [{ data: [], nextCursor: 'same' }, { data: [], nextCursor: 'same' }],
  ]) await assert.rejects(new ProjectBoundary(pages).listProjects(), /project\/list/)
})
