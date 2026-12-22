// Only the installed Core projection describes what the current reader can do.
// A resumed native thread may still advertise an earlier, single-collection
// schema. Never infer live enrollment or index availability from the enum.
function selectionFor(schema: unknown, mode: string) {
  const retrieve = schema && typeof schema === 'object' && 'oneOf' in schema && Array.isArray(schema.oneOf)
    ? schema.oneOf.find(form => form?.properties?.mode?.const === 'retrieve') : undefined
  const selections = retrieve?.properties?.selection?.oneOf
  return Array.isArray(selections)
    ? selections.find(form => form?.properties?.mode?.const === mode)?.properties : undefined
}

export function discoveryReaderFeatures(schema: unknown) {
  const properties = selectionFor(schema, 'discover')
  const choices = properties?.collection?.enum
  const collections: readonly unknown[] = Array.isArray(choices) ? choices : []
  return { collections, grouped: Boolean(properties?.collections && properties?.delivery) }
}

export function workingResearchGuidance(installed: unknown, retained?: unknown): string {
  const examples: string[] = []
  if (selectionFor(installed, 'compare') && !selectionFor(retained, 'compare')) {
    examples.push('For a comparison use {"mode":"retrieve","selection":{"mode":"compare","purpose":"Check shared assumptions","ids":["evidence:first@1","candidate:second@2"]}}. Replace ids with real handles or supply a query for suggestions.')
  }
  if (selectionFor(installed, 'contributions') && !selectionFor(retained, 'contributions')) {
    examples.push('Trace contributions with {"mode":"retrieve","selection":{"mode":"contributions","purpose":"Follow a construction","contributor":"participant.id"}}. Replace contributor with an actual participant ID, or use id and direction="incoming" for references.')
  }
  if (!examples.length) return ''
  return ['Within your assignment, rh_mission_research_read accepts these selections in Code Mode.', ...examples,
    'Check exact sources and corrections. A link alone establishes neither endorsement nor a common mathematical obstacle.'].join(' ')
}

// Keep these examples identical on fresh tools, retained threads and input errors.
export const DISCOVERY_REQUEST_GUIDANCE = [
  'Call rh_mission_research_read with {"mode":"retrieve","selection":{"mode":"discover","purpose":"Find related work","query":"search terms"}}.',
  'For a batch use {"mode":"retrieve","selection":{"mode":"discover_batch","purpose":"Compare sources","queries":[{"query":"first term"},{"query":"second term"}]}}.',
  'Put one purpose and optional delivery on selection, matching and scope on each query. For a source pass hit.read unchanged as selection under mode="retrieve".',
].join(' ')

// Also delivered as a single paragraph in the current policy for retained
// families. Include no research suggestions or inherited scientific content.
export function discoveryGuidance(schema: unknown, codeMode = false): string {
  if (!discoveryReaderFeatures(schema).grouped) return 'Check mode=usage for the installed search options and coverage.'
  return [
    DISCOVERY_REQUEST_GUIDANCE,
    codeMode
      ? 'List available collections and coverage in Code Mode with text(JSON.parse(await tools.rh_mission_research_read({"mode":"usage"})).result.collections).'
      : 'See mode=usage result.collections for available collections and coverage.',
    'Use discovery_status without collection for details.',
    'By default discover and each discover_batch query search all applicable enrolled collections together. Use collection="project" for local research and literature, "shared-library" for external publications or "mission-archive" for prior work with its original qualifications and no transferred authority. Set collections for a subset.',
    'Without either selector, corpora=["external"] searches project and shared literature without inherited research. Use corpora=["internal"] for project work alone. Unscoped source_ids always target project.',
    'Indexed text is the default. Use matching="literal" for a substring. Only "description" or "combined" requests embeddings.',
    'Read result.items[i].result for each batch query. Grouped coverage.collections gives item_offset and item_count in items. Deferred or unavailable leaves matches unknown. Continue each returned selection with cursor=next_cursor via discover, including a deferred first page, or set delivery="complete" on discover or the outer batch to wait.',
    'Previews can omit context. Use the group’s selection with cursor=details_cursor for the full page including related matches and qualifications.',
    workingResearchGuidance(schema),
  ].filter(Boolean).join(' ')
}
