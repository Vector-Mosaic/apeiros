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
  'Call rh_mission_research_read with {"mode":"retrieve","selection":{"mode":"discover","purpose":"Find a transferable argument","query":"A bound holds separately for each parameter. What makes the error uniform as the parameter grows?"}}.',
  'For a batch use {"mode":"retrieve","selection":{"mode":"discover_batch","purpose":"Compare approaches","queries":[{"query":"uniform error bound"},{"query":"Can one prove cancellation for dependent observations with known marginals?"}]}}.',
  'Put one purpose and optional delivery on selection, matching and scope on each query. For a source pass hit.read unchanged as selection under mode="retrieve".',
].join(' ')

export const EXPLORATION_GUIDANCE = [
  'Recover known work, corrections or duplicates with exact reads, Mission search or corpora=["internal"].',
  'For unfamiliar methods, analogies or prior art, describe the operation, obstacle and desired implication in query. Omit scope to explore across fields and collections when exposure is appropriate. Respect independent formulations.',
  'Unqualified multi-collection searches now pair indexed text with vector previews. Check found_by and each coverage.collections group plus other_method for separate states and cursors. A deferred method is unresolved.',
  'Progressive delivery is the default even for one collection and continuations. Set delivery="early" for first leads or delivery="complete" to wait on discover or the outer batch.',
  'Keep earlier hits. Check coverage.page_delivery even with no hits. Pending pages can still change the answer. Send result.coverage.continue_request unchanged to tools.rh_mission_research_read in this thread. It keeps the delivery choice and requests only pending bound pages. Find earlier links under mode="usage" result.open_discovery.offers, including after restart. If a shortcut is missing or expired, pass coverage.resume unchanged as selection under mode="retrieve". To adjust the wait, set only delivery on that full selection. Avoid polling. Methods in fresh_search_required need a new cut.',
  'For a deferred or later page use {...method.selection, cursor:method.next_cursor} for that exact method, including other_method. Keep all filters and its collection.',
  'For quick semantic leads even in a single collection use matching="description" with ranking_depth="preview". It also works with "combined". Full ranking can take minutes. Use it for depth where worthwhile. Delivery controls waiting, not depth.',
  'One reader, double quotes or text filters default to text. Select matching="text" for terms, "literal" for a substring, "description" for deeper semantic ranking or "combined" for semantic plus substring.',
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
    EXPLORATION_GUIDANCE,
    'Read result.items[i].result for each batch query. Grouped coverage.collections gives item_offset and item_count in items. Deferred or unavailable leaves matches unknown.',
    'Previews can omit context. Use the group’s selection with cursor=details_cursor for the full page including related matches and qualifications.',
    workingResearchGuidance(schema),
  ].filter(Boolean).join(' ')
}
