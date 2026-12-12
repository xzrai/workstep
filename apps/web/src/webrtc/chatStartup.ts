import { webrtcWorkspacePath } from './webrtcLocation'

let pending: { session: string; release: () => void } | undefined

/** Keep the existing connection screen visible while React prepares the first chat. */
export function holdChatStartup(root: HTMLElement) {
  const prefix = webrtcWorkspacePath()
  const session = new URLSearchParams(window.location.search).get('session')
  if (!prefix || !session || window.location.pathname !== prefix + '/chat') return
  const overlay = root.querySelector<HTMLElement>('.webrtc-pair-overlay')
  const sheet = document.querySelector<HTMLLinkElement>('#rtc-bootstrap-style')?.sheet
  if (!overlay || !sheet) return

  // Bootstrap removes its stylesheet as soon as React replaces the root.
  // Isolate that stylesheet so its global rules cannot affect chat layout.
  const style = document.createElement('style')
  try {
    style.textContent = Array.from(sheet.cssRules, rule => rule.cssText.replace(/^:root\b/, ':host')).join('\n')
  } catch { return }
  const cover = document.createElement('workstep-chat-startup')
  const shadow = cover.attachShadow({ mode: 'open' })
  overlay.inert = true
  const secret = overlay.querySelector('input')
  if (secret) secret.type = 'password'
  shadow.append(style, overlay)
  document.body.append(cover)

  const release = () => {
    window.clearTimeout(timeout)
    window.removeEventListener('popstate', release)
    window.removeEventListener('pagehide', release)
    cover.remove()
    pending = undefined
  }
  const timeout = window.setTimeout(release, 4000)
  window.addEventListener('popstate', release)
  window.addEventListener('pagehide', release)
  pending = { session, release }
}

export function finishChatStartup(session?: string) {
  if (pending && (!session || pending.session === session)) pending.release()
}
