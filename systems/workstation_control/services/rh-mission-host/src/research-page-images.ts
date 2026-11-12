import { createHash } from 'node:crypto'
import type { JsonObject } from './mission-bridge.js'

type ImageItem = { type: 'inputImage'; imageUrl: string } | { type: 'inputText'; text: string }
const schemas = new Set([
  'mathematical_research.research_read_result.v2',
  'mathematical_research.participant_research_read_result.v1',
  'mathematical_research.mission_semantic_result.v1',
])
const object = (value: unknown): value is JsonObject => value !== null && typeof value === 'object' && !Array.isArray(value)
const exact = (value: JsonObject, keys: string[]): boolean => Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key))

/** Only the authenticated Core read envelope is a transport instruction.
 * Never inspect arbitrary nested research records for image-like fields.
 */
export function researchPageImages(payload: JsonObject): { metadata: JsonObject; images: ImageItem[] } {
  if (!Object.hasOwn(payload, 'page_images')) return { metadata: payload, images: [] }
  const fail = (): never => { throw new Error('research_page_image_unavailable: Core page image transport is invalid') }
  if (!schemas.has(String(payload.schema_version)) || !(payload.mode === 'retrieve' || payload.operation === 'retrieve')) fail()
  const rawEnvelope = payload.page_images
  if (!object(rawEnvelope) || !exact(rawEnvelope, ['schema_version', 'items'])
      || rawEnvelope.schema_version !== 'mathematical_research.page_images.v1'
      || !Array.isArray(rawEnvelope.items) || rawEnvelope.items.length !== 1) fail()
  const envelope = rawEnvelope as JsonObject
  const images: ImageItem[] = []
  const metadataItems: JsonObject[] = []
  for (const value of envelope.items as unknown[]) {
    if (!object(value) || !exact(value, ['source_id', 'source_sha256', 'page_number', 'context_id', 'mime_type', 'sha256', 'bytes', 'data_base64'])) fail()
    const item = value as JsonObject
    if (typeof item.source_id !== 'string' || !item.source_id || typeof item.context_id !== 'string' || !item.context_id
        || typeof item.source_sha256 !== 'string' || !/^[a-f0-9]{64}$/.test(item.source_sha256)
        || !Number.isSafeInteger(item.page_number) || Number(item.page_number) < 1
        || item.mime_type !== 'image/png' || typeof item.sha256 !== 'string' || !/^[a-f0-9]{64}$/.test(item.sha256)
        || !Number.isSafeInteger(item.bytes) || Number(item.bytes) < 24 || typeof item.data_base64 !== 'string') fail()
    const encoded = item.data_base64 as string
    const bytes = Buffer.from(encoded, 'base64')
    if (bytes.length !== item.bytes || bytes.toString('base64') !== encoded
        || !bytes.subarray(0, 8).equals(Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]))
        || bytes.subarray(12, 16).toString('ascii') !== 'IHDR'
        || createHash('sha256').update(bytes).digest('hex') !== item.sha256) fail()
    const { data_base64: _data, ...metadata } = item
    metadataItems.push(metadata)
    // Keep attribution beside the image even when metadata is otherwise paged.
    images.push({ type: 'inputText', text: JSON.stringify({ page_image: metadata }) },
      { type: 'inputImage', imageUrl: `data:image/png;base64,${encoded}` })
  }
  return { metadata: { ...payload, page_images: { schema_version: envelope.schema_version, items: metadataItems } }, images }
}
