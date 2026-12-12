/**
 * Per-session chat engine-configuration persistence via localStorage.
 *
 * Records the engine / provider / model / fast-model / vision-model /
 * thinking-effort the user picked inside a given chat session, so re-entering
 * that session restores the last selection instead of falling back to defaults.
 *
 * Uses the same lazy-persist, per-(project, session) localStorage pattern as the
 * input draft (see chatDraft.ts): the page saves on session switch / unmount and
 * restores when a session loads.
 *
 * Key format: `workstep-chat-engine-config:<projectId>:<sessionId>`
 */

export interface ChatEngineConfigState {
  engine: string
  providerId: string
  model: string
  fastModel: string
  visionModel: string
  thinkingEffort: string
  /** Empty inherits the Codex/provider configuration. */
  serviceTier?: string
  /** 用户显式选了供应商「跟随默认」（区别于“从未选过”），发送时发 '' 以持久化清空。 */
  providerCleared?: boolean
  /** 'fixed' | 'orchestration' — server-persisted; mirrored for UI state. */
  modelSource?: string
}

const PREFIX = 'workstep-chat-engine-config'

interface EngineProviderCompatibility {
  id: string
  provider_protocols?: string[]
  provider_auth_kinds?: string[]
  supports_provider?: boolean
}

interface ProviderCompatibility {
  auth_kind?: string
  id: string
  protocol?: string
  protocols?: string[]
  enabled?: boolean
}

export const EMPTY_ENGINE_CONFIG: ChatEngineConfigState = {
  engine: '',
  providerId: '',
  model: '',
  fastModel: '',
  visionModel: '',
  thinkingEffort: '',
  providerCleared: false,
  modelSource: 'fixed',
}

function key(projectId: string, sessionId: string): string {
  return `${PREFIX}:${projectId}:${sessionId}`
}

/** Whether the config carries any explicit user selection (vs all-empty defaults). */
export function hasChatEngineConfig(config: ChatEngineConfigState): boolean {
  return Boolean(
    config.engine || config.providerId || config.model
    || config.fastModel || config.visionModel || config.thinkingEffort
    || config.modelSource === 'orchestration' || config.modelSource?.startsWith('orchestration:')
    || config.serviceTier
    || config.providerCleared,
  )
}

export function saveChatEngineConfig(
  projectId: string,
  sessionId: string,
  config: ChatEngineConfigState,
): void {
  if (!projectId || !sessionId) return
  try {
    const k = key(projectId, sessionId)
    if (hasChatEngineConfig(config)) {
      localStorage.setItem(k, JSON.stringify(config))
    } else {
      localStorage.removeItem(k)
    }
  } catch {
    /* storage full or unavailable — silently ignore */
  }
}

/**
 * Always returns a fully-populated state (fields default to '') so callers can
 * read fields directly. An all-empty result means no selection was recorded.
 */
export function loadChatEngineConfig(projectId: string, sessionId: string): ChatEngineConfigState {
  if (!projectId || !sessionId) return { ...EMPTY_ENGINE_CONFIG }
  try {
    const raw = localStorage.getItem(key(projectId, sessionId))
    if (!raw) return { ...EMPTY_ENGINE_CONFIG }
    const parsed = JSON.parse(raw) as Partial<ChatEngineConfigState>
    return {
      engine: parsed_string(parsed.engine),
      modelSource: typeof parsed.modelSource === 'string' && /^orchestration(:[a-zA-Z0-9_-]{1,64})?$/.test(parsed.modelSource) ? parsed.modelSource : 'fixed',
      providerId: parsed_string(parsed.providerId),
      model: parsed_string(parsed.model),
      fastModel: parsed_string(parsed.fastModel),
      visionModel: parsed_string(parsed.visionModel),
      thinkingEffort: parsed_string(parsed.thinkingEffort),
      ...(parsed.serviceTier ? { serviceTier: parsed_string(parsed.serviceTier) } : {}),
      providerCleared: parsed.providerCleared === true,
    }
  } catch {
    return { ...EMPTY_ENGINE_CONFIG }
  }
}

function parsed_string(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

export function clearChatEngineConfig(projectId: string, sessionId: string): void {
  if (!projectId || !sessionId) return
  try {
    localStorage.removeItem(key(projectId, sessionId))
  } catch {
    /* ignore */
  }
}

export function clearIncompatibleProvider(
  config: ChatEngineConfigState,
  engines: readonly EngineProviderCompatibility[],
  providers: readonly ProviderCompatibility[],
): ChatEngineConfigState {
  if (!config.engine || !config.providerId) return config
  const engine = engines.find((item) => item.id === config.engine)
  const provider = providers.find((item) => item.id === config.providerId)
  if (!engine || !provider || (!provider.auth_kind && !provider.protocol)) return config
  const compatible = Boolean(
    engine.supports_provider
    && (provider.auth_kind ? engine.provider_auth_kinds?.includes(provider.auth_kind)
      : engine.provider_protocols?.includes(provider.protocol || '')),
  )
  if (compatible) return config
  const next = { ...config, providerId: '' }
  delete next.serviceTier
  return next
}
