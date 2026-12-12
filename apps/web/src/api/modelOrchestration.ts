import { request } from './transport'

export interface OrchestrationProviderEntry {
  provider_id: string
  enabled: boolean
  quota_threshold: number
  models?: string[]
  model?: string
  plan_model?: string
  fast_model?: string
}

export interface OrchestrationEngineEntry {
  engine_id: string
  default_model?: string
  enabled: boolean
  providers: OrchestrationProviderEntry[]
}

export interface ChainThresholds { window: number; credits: number; balance: number }

export interface NamedChain {
  id: string
  name: string
  entries: OrchestrationEngineEntry[]
}

export interface OrchestrationConfig {
  chains?: NamedChain[]
  version: number
  revision: number
  thresholds?: ChainThresholds
  enabled_default: boolean
  entries: OrchestrationEngineEntry[]
}

export interface OrchestrationProviderOption {
  provider_id: string
  name: string
  kind: 'account' | 'api'
}

export const modelOrchestrationApi = {
  getConfig: async () =>
    request<OrchestrationConfig>('/model-orchestration/config'),

  saveConfig: async (config: {
    enabled_default: boolean
    entries: OrchestrationEngineEntry[]
    thresholds?: ChainThresholds
    chains?: NamedChain[]
    expected_revision?: number | null
  }) =>
    request<OrchestrationConfig>('/model-orchestration/config', {
      method: 'PUT',
      body: JSON.stringify(config),
    }),

  providerOptions: async (engineId: string) =>
    request<{ options: OrchestrationProviderOption[] }>(
      `/model-orchestration/provider-options/${encodeURIComponent(engineId)}`,
    ),
}

export interface ChainStep {
  engine_id: string
  provider_id: string
  reason: string
  retry_at?: number
}

export interface OrchestrationTrace {
  authorized?: boolean
  revision?: number
  path?: ChainStep[]
  switch?: {
    from_engine?: string
    from_provider?: string
    to_engine?: string
    to_provider?: string
    reason?: string
    at?: string
  }
}
