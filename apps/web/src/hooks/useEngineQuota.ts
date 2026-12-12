import { useCallback, useEffect, useRef, useState } from 'react'
import { engineApi, type UnifiedQuotaResult } from '../api/client'

interface QuotaTarget {
  engineId?: string
  providerId?: string
  all?: boolean
}

/**
 * `target` selects which account the caller considers current; it no longer
 * narrows the request. Fetching the whole set once means switching the popover
 * between the focused engine and 全部 is pure local state instead of another
 * round trip — and both tabs read the same warm cache key.
 */
export function useEngineQuota(projectId: string | undefined, engine: string, conversationKey = '', enabled = true, target?: QuotaTarget) {
  const [snapshot, setSnapshot] = useState<{ projectId: string; result: UnifiedQuotaResult } | null>(null)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState(false)
  const requestId = useRef(0)
  const scope = projectId || ''
  const targetProvider = target?.providerId
  const current = Boolean(target)
  const refresh = useCallback(async (force = true, override?: QuotaTarget) => {
    if (!enabled) return
    const id = ++requestId.current
    setRefreshing(true)
    setError(false)
    try {
      const result = current
        ? await engineApi.quotas(scope, force, override || { all: true })
        : await engineApi.quotas(scope, force)
      if (!Array.isArray(result?.engines)) throw new Error('Invalid quota response')
      if (requestId.current === id) setSnapshot(previous => {
        // A single-account refresh returns one entry; keep the rest of the set.
        if (!override || previous?.projectId !== scope) return {projectId: scope, result}
        const others = previous.result.engines.filter(entry => entry.provider_id !== override.providerId)
        return {projectId: scope, result: {...result, engines: [...others, ...result.engines]}}
      })
    } catch (failure) {
      if (requestId.current === id) {
        setSnapshot(null)
        setError(true)
      }
    } finally {
      if (requestId.current === id) setRefreshing(false)
    }
  }, [scope, enabled, current])
  useEffect(() => {
    void refresh(false)
    return () => { requestId.current += 1 }
  }, [refresh, conversationKey])
  const result = snapshot?.projectId === scope ? snapshot.result : null
  const entries = result?.engines.filter(entry => entry.supported) ?? []
  const selected = entries.find(entry => entry.engine_id === engine && (entry.provider_id || '') === (targetProvider || ''))
  return {entries, collectedAt: result?.collected_at, quota: selected?.status === 'ok' ? selected.quota : null, refreshing, refresh, error}
}
