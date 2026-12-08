import { startTransition, useEffect, useOptimistic, useState } from 'react'
import { useSearchParams } from 'react-router-dom'

export function taskListPath(project: string, workflowId: string): string {
  const params = new URLSearchParams({ project, workflow: workflowId })
  return `/tasks?${params.toString()}`
}

export function useTaskRoute(optimistic = false) {
  const [params, setParams] = useSearchParams()
  const routeTaskId = params.get('task')
  const [dismissedTaskId, setDismissedTaskId] = useState<string | null>(null)
  const [selectedTaskId, selectTask] = useOptimistic(routeTaskId)
  useEffect(() => { setDismissedTaskId(null) }, [routeTaskId])
  return {
    taskId: selectedTaskId === dismissedTaskId ? null : selectedTaskId,
    openTask(taskId: string, project?: string, workflowId?: string) {
      setDismissedTaskId(null)
      const next = new URLSearchParams(params)
      next.set('task', taskId)
      if (project) next.set('project', project)
      if (workflowId) next.set('workflow', workflowId)
      startTransition(() => {
        if (optimistic) selectTask(taskId)
        setParams(next)
      })
    },
    closeTask() {
      // Dismiss urgently; router transitions can wait behind streaming renders.
      setDismissedTaskId(selectedTaskId)
      // A previous entry may still be a task detail (task switching or a mobile
      // overlay). Closing must explicitly clear the selection, not step back.
      const next = new URLSearchParams(params)
      next.delete('task')
      setParams(next, { replace: true })
    },
  }
}
