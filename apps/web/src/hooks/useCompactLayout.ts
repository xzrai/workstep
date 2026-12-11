import { useSyncExternalStore } from 'react'
import { skinContract } from '../skins/contract'

const query = `(max-width: ${skinContract.breakpoint}px)`
function subscribe(callback: () => void) {
  const media = window.matchMedia(query)
  media.addEventListener('change', callback)
  return () => media.removeEventListener('change', callback)
}
function getSnapshot() {
  return typeof window !== 'undefined' && (window.matchMedia?.(query).matches ?? window.innerWidth <= 1023)
}
const skipSubscription = () => () => {}
const inactive = () => false

export function useCompactLayout(enabled = true) {
  return useSyncExternalStore(enabled ? subscribe : skipSubscription, enabled ? getSnapshot : inactive, enabled ? getSnapshot : inactive)
}
