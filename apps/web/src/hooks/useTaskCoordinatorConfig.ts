import { useProjectProviders } from './useProjectProviders'
import { useEffect, useRef, useState } from 'react'
import { taskApi, type CoordinatorConfig } from '../api/client'
import { useI18n, type TKey } from '../i18n'
import { publishEngineCatalog } from '../stores/engineAvailabilityStore'

type ConfigField = 'engine' | 'provider' | 'model' | 'fastModel' | 'visionModel' | 'thinkingEffort' | 'modelSource'

const ERROR_KEYS: Record<ConfigField, TKey> = {
  engine: 'taskDetail.engineSwitchFailed',
  provider: 'taskDetail.engineSwitchFailed',
  model: 'taskDetail.modelSwitchFailed',
  fastModel: 'taskDetail.fastModelSwitchFailed',
  visionModel: 'taskDetail.visionModelSwitchFailed',
  thinkingEffort: 'taskDetail.effortSwitchFailed',
  modelSource: 'taskDetail.modelSwitchFailed',
}

/** Owns loading and updating the coordinator engine selection for one task. */
export function useTaskCoordinatorConfig(taskId: string, projectId: string) {
  const { t } = useI18n()
  const [config, setConfig] = useState<CoordinatorConfig | null>(null)
  const providers = useProjectProviders(projectId)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const saveInFlight = useRef(false)

  useEffect(() => {
    let active = true
    if (!taskId || !projectId) {
      setConfig(null)
      return () => { active = false }
    }
    void taskApi.coordinatorConfig(taskId, projectId).then((loaded) => {
      if (!active) return
      setConfig(loaded)
      publishEngineCatalog(loaded.available_engines)
      setError('')
    }).catch((reason) => {
      if (active) setError(reason instanceof Error ? reason.message : t('taskDetail.coordinatorEngineLoadFailed'))
    })
    return () => { active = false }
  }, [taskId, projectId, t])

  const save = async (field: ConfigField, value: string) => {
    if (!taskId || !projectId || saveInFlight.current || (field !== 'engine' && !config)) return
    saveInFlight.current = true
    setSaving(true)
    setError('')
    setNotice('')
    const configured = config?.configured
    const engine = field === 'engine' ? value || null
      : field === 'modelSource' ? configured?.engine ?? null : configured?.engine || config?.resolved.engine || null
    const provider = field === 'engine'
      ? value === 'pydantic_ai' ? configured?.provider_id || null : null
      : field === 'provider' ? value || null : configured?.provider_id || null
    const clearModels = field === 'engine' || field === 'provider'
    try {
      const selection = await taskApi.updateCoordinatorConfig(
        taskId, projectId, engine,
        clearModels || field === 'modelSource' ? null : field === 'model' ? value || null : configured?.model ?? null,
        clearModels ? null : field === 'fastModel' ? value || null : configured?.fast_model ?? null,
        clearModels ? null : field === 'visionModel' ? value || null : configured?.vision_model ?? null,
        field === 'thinkingEffort' ? value || null : configured?.thinking_effort || null,
        provider,
        ...(field === 'modelSource' ? [value] as const : []),
      )
      setConfig((current) => current ? { ...current, ...selection } : current)
      setNotice(t('taskDetail.coordinatorSaved'))
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : t(ERROR_KEYS[field]))
    } finally {
      saveInFlight.current = false
      setSaving(false)
    }
  }

  return {
    config, providers, saving, error, notice,
    onEngineChange: (value: string) => save('engine', value),
    onProviderChange: (value: string) => save('provider', value),
    onModelChange: (value: string) => save('model', value),
    onFastModelChange: (value: string) => save('fastModel', value),
    onVisionModelChange: (value: string) => save('visionModel', value),
    onThinkingEffortChange: (value: string) => save('thinkingEffort', value),
    onModelSourceChange: (value: string) => save('modelSource', value),
  }
}
