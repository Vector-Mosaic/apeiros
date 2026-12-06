import { randomUUID } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'

/** Keep every materialized rule well under Antigravity's 24 KB per-file truncation cutoff. */
export const DEFAULT_MAX_RULE_FILE_BYTES = 18_000
const MIN_RULE_FILE_BYTES = 256
const HARD_MAX_RULE_FILE_BYTES = 22_000
const ALWAYS_ON_FRONTMATTER = '---\ntrigger: always_on\n---\n\n'
const SLUG_RE = /^[a-z0-9][a-z0-9_-]*$/

export interface TrustedRuleSection {
  readonly slug: string
  readonly content: string
}

export interface MaterializeTrustedRulesOptions {
  readonly maxBytesPerFile?: number
}

function splitLongLineUtf8(line: string, maxBytes: number): string[] {
  const parts: string[] = []
  let current = ''
  let currentBytes = 0
  for (const ch of line) {
    const chBytes = Buffer.byteLength(ch, 'utf8')
    if (currentBytes + chBytes > maxBytes && current.length > 0) {
      parts.push(current)
      current = ch
      currentBytes = chBytes
    } else {
      current += ch
      currentBytes += chBytes
    }
  }
  if (current.length > 0) parts.push(current)
  return parts
}

function chunkSectionContent(content: string, maxPayloadBytes: number): string[] {
  const normalized = content.replace(/\r\n/g, '\n')
  const rawLines = normalized.split('\n')
  const lines: string[] = []
  for (const rawLine of rawLines) {
    if (Buffer.byteLength(rawLine, 'utf8') <= maxPayloadBytes) {
      lines.push(rawLine)
    } else {
      lines.push(...splitLongLineUtf8(rawLine, maxPayloadBytes))
    }
  }
  const chunks: string[] = []
  let currentLines: string[] = []
  let currentBytes = 0
  for (const line of lines) {
    const lineBytes = Buffer.byteLength(line, 'utf8')
    const sepBytes = currentLines.length === 0 ? 0 : 1
    if (currentLines.length > 0 && currentBytes + sepBytes + lineBytes > maxPayloadBytes) {
      chunks.push(currentLines.join('\n'))
      currentLines = [line]
      currentBytes = lineBytes
    } else {
      currentLines.push(line)
      currentBytes += sepBytes + lineBytes
    }
  }
  if (currentLines.length > 0) {
    chunks.push(currentLines.join('\n'))
  }
  return chunks
}

async function writeFileAtomic(targetPath: string, content: string): Promise<void> {
  const tempPath = `${targetPath}.tmp-${process.pid}-${randomUUID().slice(0, 8)}`
  await fs.promises.writeFile(tempPath, content, { encoding: 'utf8', mode: 0o600 })
  await fs.promises.rename(tempPath, targetPath)
}

/**
 * Materialize trusted Host developer/policy rules into `<workspaceRoot>/.agents/rules/`.
 * Every file is bounded strictly below Antigravity's 24 KB rule truncation limit, and
 * stale `rh_*.md` files from previous revisions are removed atomically after writing.
 */
export async function materializeTrustedRules(
  workspaceRoot: string,
  sections: readonly TrustedRuleSection[],
  options: MaterializeTrustedRulesOptions = {},
): Promise<readonly string[]> {
  if (!workspaceRoot || !path.isAbsolute(workspaceRoot)) {
    throw new Error('workspaceRoot must be an absolute path')
  }
  const maxBytesPerFile = options.maxBytesPerFile ?? DEFAULT_MAX_RULE_FILE_BYTES
  if (
    !Number.isSafeInteger(maxBytesPerFile) ||
    maxBytesPerFile < MIN_RULE_FILE_BYTES ||
    maxBytesPerFile > HARD_MAX_RULE_FILE_BYTES
  ) {
    throw new Error(
      `maxBytesPerFile must be an integer between ${MIN_RULE_FILE_BYTES} and ${HARD_MAX_RULE_FILE_BYTES}`,
    )
  }
  const frontmatterBytes = Buffer.byteLength(ALWAYS_ON_FRONTMATTER, 'utf8')
  const trailingNewlineBytes = 1
  const maxPayloadBytes = maxBytesPerFile - frontmatterBytes - trailingNewlineBytes
  if (maxPayloadBytes < 64) {
    throw new Error('maxBytesPerFile leaves insufficient room for rule payload')
  }

  const rulesDir = path.join(workspaceRoot, '.agents', 'rules')
  await fs.promises.mkdir(rulesDir, { recursive: true, mode: 0o700 })

  const writtenFileNames = new Set<string>()
  const writtenPaths: string[] = []
  let sectionOrdinal = 0
  for (const section of sections) {
    if (!SLUG_RE.test(section.slug)) {
      throw new Error(`Invalid trusted rule slug: ${section.slug}`)
    }
    const trimmed = section.content.trim()
    if (!trimmed) continue
    sectionOrdinal += 1
    const nn = String(sectionOrdinal).padStart(2, '0')
    const chunks = chunkSectionContent(section.content, maxPayloadBytes)
    for (let partIndex = 0; partIndex < chunks.length; partIndex += 1) {
      const part = String(partIndex + 1).padStart(2, '0')
      const fileName = `rh_${nn}_${section.slug}_${part}.md`
      const body = `${ALWAYS_ON_FRONTMATTER}${chunks[partIndex]!}\n`
      if (Buffer.byteLength(body, 'utf8') > maxBytesPerFile) {
        throw new Error(`Materialized rule ${fileName} exceeded ${maxBytesPerFile} UTF-8 bytes`)
      }
      const targetPath = path.join(rulesDir, fileName)
      await writeFileAtomic(targetPath, body)
      writtenFileNames.add(fileName)
      writtenPaths.push(targetPath)
    }
  }

  const existingEntries = await fs.promises.readdir(rulesDir, { withFileTypes: true })
  for (const entry of existingEntries) {
    if (!entry.isFile()) continue
    if (entry.name.startsWith('rh_') && entry.name.endsWith('.md') && !writtenFileNames.has(entry.name)) {
      await fs.promises.unlink(path.join(rulesDir, entry.name))
    }
  }

  writtenPaths.sort()
  return writtenPaths
}
