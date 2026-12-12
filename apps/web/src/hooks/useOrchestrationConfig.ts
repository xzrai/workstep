import { useI18n } from '../i18n'
import { useEffect, useState } from 'react'
import { modelOrchestrationApi, type OrchestrationConfig } from '../api/modelOrchestration'

const updates = new Set<(config: OrchestrationConfig) => void>()

export function publishOrchestration(config: OrchestrationConfig) {
  updates.forEach(update => update(config))
}

export function useOrchestrationConfig(enabled: boolean) {
  const [config, setConfig] = useState<OrchestrationConfig>()
  useEffect(() => {
    if (!enabled) return
    let pending = true
    const update = (next: OrchestrationConfig) => {
      pending = false
      setConfig(next)
    }
    updates.add(update)
    modelOrchestrationApi.getConfig().then(next => {
      if (pending) update(next)
    }).catch(() => undefined)
    return () => {
      pending = false
      updates.delete(update)
    }
  }, [enabled])
  return config
}

export function useModelSourceOptions(source: string, enabled: boolean) {
  const { t } = useI18n()
  const config = useOrchestrationConfig(enabled)
  const selectedChain = source === 'orchestration' ? config : config?.chains?.find(item => 'orchestration:' + item.id === source)
  const options = [
    { value: 'fixed', label: t('coord.modelSourceFixed'), disabled: false },
    { value: 'orchestration', label: config?.chains?.length ? t('modelOrchestration.defaultChain') : t('coord.modelSourceOrchestration'), disabled: false },
    ...(config?.chains ?? []).map(chain => ({ value: 'orchestration:' + chain.id, label: chain.name, disabled: false })),
    ...(config && source !== 'fixed' && !selectedChain ? [{ value: source, label: t('modelOrchestration.deletedChain'), disabled: true }] : []),
  ]
  return { selectedChain, options }
}

export function chainModels(chain?: Pick<OrchestrationConfig, 'entries'>) {
  const ids = new Set(chain?.entries.filter(e => e.enabled).flatMap(e =>
    e.providers.filter(p => p.enabled).flatMap(p => p.models ?? [])))
  return Array.from(ids, id => ({ id, label: id, description: null }))
}
