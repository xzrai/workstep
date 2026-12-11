import { useEffect, useReducer, useState } from 'react'
import { scheduleApi } from '../api/schedule'

const PAGE_SIZE = 50

export function useScheduleRunPage(projectId: string, scheduleId: string | null, onError: (message: string) => void) {
  const [filter, setFilter] = useState('all')
  const scope = JSON.stringify([projectId, scheduleId, filter])
  const [position, setPosition] = useState({ scope, page: 0 })
  if (position.scope !== scope) setPosition({ scope, page: 0 })
  const page = position.scope === scope ? position.page : 0
  const pageKey = JSON.stringify([scope, page])
  const [revision, refresh] = useReducer((value: number) => value + 1, 0)
  const [result, setResult] = useState<{
    key: string
    data: Awaited<ReturnType<typeof scheduleApi.runs>>
  }>()
  useEffect(() => {
    if (!projectId || !scheduleId) { setResult(undefined); return }
    let active = true
    let timer: ReturnType<typeof setTimeout> | undefined
    async function load(id: string) {
      try {
        const data = await scheduleApi.runs(projectId, id, PAGE_SIZE, page * PAGE_SIZE, filter === 'all' ? undefined : filter)
        if (!active) return
        setResult({ key: pageKey, data })
        if (data.has_active) timer = setTimeout(() => void load(id), 1500)
      } catch (error) { if (active) onError((error as Error).message) }
    }
    void load(scheduleId)
    return () => { active = false; clearTimeout(timer) }
  }, [projectId, scheduleId, filter, page, pageKey, revision, onError])

  const data = result?.key === pageKey ? result.data : undefined
  return {
    filter, setFilter, page, pageKey, refresh, setPage: (page: number) => setPosition({ scope, page }),
    loaded: !!data, runs: data?.runs ?? [], running: !!data?.has_active, hasMore: !!data?.has_more,
  }
}
