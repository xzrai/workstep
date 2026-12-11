import { zhCNT, type TFunction, type TKey } from './i18n'

export const DEFAULT_EXECUTION_ENGINE = 'pydantic_ai'

const EXECUTION_ENGINE_ORDER: Record<string, number> = {
  pydantic_ai: 0,
  claude_agent_sdk: 1,
  codex_sdk: 2,
  claude: 3,
  codex: 4,
}

export const ENGINE_LABELS: Record<string, TKey> = {
  claude: 'engine.label.claude',
  codex: 'engine.label.codex',
  hermes: 'engine.label.hermes',
  opencode: 'engine.label.opencode',
  codebuddy: 'engine.label.codebuddy',
  cursor: 'engine.label.cursor',
  qoder_sdk: 'engine.label.qoder_sdk',
  openclaw: 'engine.label.openclaw',
  pydantic_ai: 'engine.label.pydantic_ai',
  claude_agent_sdk: 'engine.label.claude_agent_sdk',
  codex_sdk: 'engine.label.codex_sdk',
  deepseek_harness: 'engine.label.deepseek_harness',
  antigravity: 'engine.label.antigravity',
  grok_build: 'engine.label.grok_build',
  tau: 'engine.label.tau',
}

export const ENGINE_DESCRIPTIONS: Record<string, TKey> = {
  claude: 'engine.description.claude',
  codex: 'engine.description.codex',
  hermes: 'engine.description.hermes',
  opencode: 'engine.description.opencode',
  codebuddy: 'engine.description.codebuddy',
  cursor: 'engine.description.cursor',
  qoder_sdk: 'engine.description.qoder_sdk',
  openclaw: 'engine.description.openclaw',
  pydantic_ai: 'engine.description.pydantic_ai',
  claude_agent_sdk: 'engine.description.claude_agent_sdk',
  codex_sdk: 'engine.description.codex_sdk',
  deepseek_harness: 'engine.description.deepseek_harness',
  antigravity: 'engine.description.antigravity',
  grok_build: 'engine.description.grok_build',
  tau: 'engine.description.tau',
}

export const ENGINE_COLORS: Record<string, string> = {
  claude: '#d97757',
  codex: '#2563eb',
  hermes: '#18181b',
  opencode: '#006e7d',
  codebuddy: '#155eef',
  cursor: '#0f62fe',
  qoder_sdk: '#0891b2',
  openclaw: '#7c3aed',
  pydantic_ai: '#db2777',
  claude_agent_sdk: '#ea580c',
  codex_sdk: '#2563eb',
  deepseek_harness: '#4d6bfe',
  antigravity: '#4285f4',
  grok_build: '#52525b',
  tau: '#d97706',
}

const DEFAULT_ENGINE_COLOR = '#6b7280'

const DEFAULT_ENGINE_ICONS: Record<string, string> = {
  claude: 'claude',
  claude_agent_sdk: 'claude',
  codex: 'codex',
  codex_sdk: 'codex',
  cursor: 'cursor',
  grok_build: 'cursor',
  qoder_sdk: 'qoder',
  tau: 'tau',
  hermes: 'hermes',
  opencode: 'opencode',
  openclaw: 'openclaw',
  deepseek_harness: 'deepseek',
  antigravity: 'antigravity',
  codebuddy: 'codebuddy',
  pydantic_ai: 'pydantic_ai',
}

export interface EngineMetadataInput {
  id: string
  name?: string
  description?: string
  icon?: string | null
  color?: string | null
  display_order?: number | null
  built_in?: boolean
  usage_cache_input_included?: boolean
  supports_goal_mode?: boolean
}

interface CachedEngineMetadata {
  name?: string
  description?: string
  icon?: string | null
  color?: string | null
  display_order?: number | null
  built_in?: boolean
  usage_cache_input_included?: boolean
  supports_goal_mode?: boolean
}

const metadataCache = new Map<string, CachedEngineMetadata>()

export function publishEngineMetadata(engines: readonly EngineMetadataInput[]) {
  for (const engine of engines) {
    if (!engine.id) continue
    const next: CachedEngineMetadata = { ...metadataCache.get(engine.id) }
    if (engine.name !== undefined) next.name = engine.name
    if (engine.description !== undefined) next.description = engine.description
    if (engine.icon !== undefined) next.icon = engine.icon
    if (engine.color !== undefined) next.color = engine.color
    if (engine.display_order !== undefined) next.display_order = engine.display_order
    if (engine.built_in !== undefined) next.built_in = engine.built_in
    if (engine.usage_cache_input_included !== undefined) next.usage_cache_input_included = engine.usage_cache_input_included
    if (engine.supports_goal_mode !== undefined) next.supports_goal_mode = engine.supports_goal_mode
    metadataCache.set(engine.id, next)
  }
}

export function resetEngineMetadataForTests() {
  metadataCache.clear()
}

export function engineLabel(id: string, t: TFunction = zhCNT) {
  return ENGINE_LABELS[id] ? t(ENGINE_LABELS[id]) : metadataCache.get(id)?.name || id
}

export function engineDescription(id: string, t: TFunction = zhCNT) {
  return ENGINE_DESCRIPTIONS[id] ? t(ENGINE_DESCRIPTIONS[id]) : metadataCache.get(id)?.description || t('engine.defaultDescription')
}

export function engineIcon(id: string): string | null {
  const cached = metadataCache.get(id)?.icon
  if (cached) return cached
  return DEFAULT_ENGINE_ICONS[id] ?? null
}

export function engineColor(id: string): string {
  const cached = metadataCache.get(id)?.color
  if (cached) return cached
  return ENGINE_COLORS[id] ?? DEFAULT_ENGINE_COLOR
}

export function isBuiltInEngine(engine: { id: string; built_in?: boolean } | string): boolean {
  if (typeof engine === 'string') {
    const cached = metadataCache.get(engine)?.built_in
    return typeof cached === 'boolean' ? cached : engine === DEFAULT_EXECUTION_ENGINE
  }
  if (typeof engine.built_in === 'boolean') return engine.built_in
  const cached = metadataCache.get(engine.id)?.built_in
  return typeof cached === 'boolean' ? cached : engine.id === DEFAULT_EXECUTION_ENGINE
}

export function engineSupportsGoalMode(engine: { id: string; supports_goal_mode?: boolean } | string): boolean {
  if (typeof engine === 'string') {
    const cached = metadataCache.get(engine)?.supports_goal_mode
    return typeof cached === 'boolean' ? cached : engine === 'codex_sdk'
  }
  if (typeof engine.supports_goal_mode === 'boolean') return engine.supports_goal_mode
  const cached = metadataCache.get(engine.id)?.supports_goal_mode
  return typeof cached === 'boolean' ? cached : engine.id === 'codex_sdk'
}

export function engineUsageCacheInputIncluded(id: string): boolean {
  const cached = metadataCache.get(id)?.usage_cache_input_included
  if (typeof cached === 'boolean') return cached
  return id !== 'claude' && id !== 'claude_agent_sdk'
}

export function sortExecutionEngines<T extends { id: string; installed?: boolean; display_order?: number | null }>(
  engines: readonly T[],
) {
  const priority = (engine: T) =>
    engine.display_order
    ?? metadataCache.get(engine.id)?.display_order
    ?? EXECUTION_ENGINE_ORDER[engine.id]
    ?? Number.MAX_SAFE_INTEGER
  return [...engines].sort((a, b) => {
    return priority(a) - priority(b) || Number(Boolean(b.installed)) - Number(Boolean(a.installed))
  })
}
