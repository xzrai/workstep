import type { EngineInfo, engineApi } from '../api/engine'
import type { TFunction } from '../i18n'

export function detectedEngines<
  T extends { installed: boolean; built_in?: boolean; enabled?: boolean; disabled?: boolean }
>(engines: T[]) {
  return engines.filter(
    (engine) => engine.installed && !engine.built_in && engine.enabled !== false && !engine.disabled
  )
}

export function validProviderUrl(address: string) {
  try {
    return ['https:', 'http:'].includes(new URL(address).protocol)
  } catch {
    return false
  }
}

type ConnectionApi = Pick<typeof engineApi, 'saveConfig' | 'setDefaultModel' | 'test' | 'setExecutionConfig'>

export async function verifyQuickStartEngine(
  api: ConnectionApi,
  engine: Pick<EngineInfo, 'id' | 'config'>,
  changes: Record<string, string>,
  model: string,
  t: TFunction
) {
  const input = { values: { ...engine.config?.values, ...changes } }
  // Saving settings invalidates the daemon's previous connectivity check.
  if (Object.keys(changes).length) {
    const saved = await api.saveConfig(engine.id, input)
    if (saved.saved === false) throw new Error(saved.message || t('quickStart.configSaveFailed'))
  }
  if (model) {
    const saved = await api.setDefaultModel(engine.id, model)
    if (!saved.saved) throw new Error(t('quickStart.modelSaveFailed'))
  }
  const result = await api.test(engine.id, input, model || undefined)
  if (!result.success) throw new Error(result.message || t('quickStart.testFailedHint'))
  const saved = await api.setExecutionConfig(engine.id)
  if (!saved.saved) throw new Error(t('quickStart.configSaveFailed'))
}
