import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import test from 'node:test'
import { researchPageImages } from './research-page-images.js'

const png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/oAAAAABJRU5ErkJggg=='
export function pageImageFixture() {
  const bytes = Buffer.from(png, 'base64')
  return { schema_version: 'mathematical_research.page_images.v1', items: [{ source_id: 'source.fixture',
    source_sha256: 'a'.repeat(64), page_number: 3, context_id: 'rd1:fixture:page3', mime_type: 'image/png',
    sha256: createHash('sha256').update(bytes).digest('hex'), bytes: bytes.length, data_base64: png }] }
}

test('exact Core page image becomes a native image with source attribution, while nested data stays text', () => {
  const source = { schema_version: 'mathematical_research.participant_research_read_result.v1', mode: 'retrieve',
    project_commit_cut: 42, result: { items: [{ raw_data: { page_images: pageImageFixture() } }], next_cursor: null },
    page_images: pageImageFixture() }
  const output = researchPageImages(source)
  assert.deepEqual(output.metadata.result, source.result)
  assert.equal(output.metadata.project_commit_cut, 42)
  assert.equal((output.metadata.page_images as any).items[0].data_base64, undefined)
  assert.deepEqual(output.images[1], { type: 'inputImage', imageUrl: `data:image/png;base64,${png}` })
  assert.deepEqual(JSON.parse((output.images[0] as { text: string }).text).page_image,
    (output.metadata.page_images as any).items[0])
  assert.equal(source.page_images.items[0]!.data_base64, png)
  assert.deepEqual(researchPageImages({ result: source.result }).images, [])
})

test('image transport refuses malformed digest, extent, type, and unqualified envelopes', () => {
  for (const change of [{ sha256: 'b'.repeat(64) }, { bytes: 4 }, { mime_type: 'application/pdf' },
    { data_base64: png + '\n' }, { page_number: 0 }, { arbitrary: 'field' }]) {
    const page_images = pageImageFixture()
    Object.assign(page_images.items[0]!, change)
    assert.throws(() => researchPageImages({ schema_version: 'mathematical_research.research_read_result.v2',
      mode: 'retrieve', page_images }), /research_page_image_unavailable/)
  }
  assert.throws(() => researchPageImages({ schema_version: 'raw_research_data', mode: 'retrieve',
    page_images: pageImageFixture() }), /research_page_image_unavailable/)
})
