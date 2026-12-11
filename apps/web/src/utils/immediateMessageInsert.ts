const storageKey = 'workstep.immediateMessageInsert'
let sessionOverride: boolean | undefined

export function immediateMessageInsertEnabled(): boolean {
  if (sessionOverride !== undefined) return sessionOverride
  try { return window.localStorage.getItem(storageKey) === 'true' }
  catch { return false }
}

export function saveImmediateMessageInsert(enabled: boolean) {
  try {
    window.localStorage.setItem(storageKey, String(enabled))
    sessionOverride = undefined
  } catch {
    sessionOverride = enabled
  }
}
