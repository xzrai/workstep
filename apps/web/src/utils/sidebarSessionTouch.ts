interface GestureOptions {
  delay?: number
  onMenu: (x: number, y: number) => void
  onDrag: (x: number, y: number) => void
  onDrop: () => void
  onFinish: () => void
  onSuppressClick: () => void
}

/** Keep native scrolling until the hold completes, then reserve this touch for reordering. */
export function startSessionTouchGesture(
  start: { pointerId: number; clientX: number; clientY: number; currentTarget: HTMLElement },
  options: GestureOptions,
): () => void {
  const doc = start.currentTarget.ownerDocument
  const win = doc.defaultView!
  let held = false
  let dragging = false
  let finished = false
  const timer = win.setTimeout(() => {
    held = true
    options.onSuppressClick()
    options.onMenu(start.clientX, start.clientY)
  }, options.delay ?? 500)
  const finish = (save = false) => {
    if (finished) return
    finished = true
    win.clearTimeout(timer)
    doc.removeEventListener('touchmove', move)
    doc.removeEventListener('touchend', end)
    doc.removeEventListener('touchcancel', cancel)
    doc.removeEventListener('pointercancel', pointerCancel)
    doc.removeEventListener('contextmenu', contextMenu, true)
    doc.removeEventListener('keydown', key)
    win.removeEventListener('blur', cancel)
    if (save && dragging) options.onDrop()
    if (held) options.onSuppressClick()
    options.onFinish()
  }
  const move = (event: TouchEvent) => {
    if (event.touches.length !== 1) { finish(); return }
    const touch = event.touches[0]
    const moved = Math.hypot(touch.clientX - start.clientX, touch.clientY - start.clientY) > 8
    if (!held) { if (moved) finish(); return }
    event.preventDefault()
    if (moved) dragging = true
    if (dragging) options.onDrag(touch.clientX, touch.clientY)
  }
  const end = (event: TouchEvent) => {
    // Suppress compatibility mouse events so releasing a hold cannot dismiss or activate the menu.
    if (held) event.preventDefault()
    finish(true)
  }
  const cancel = () => finish()
  const pointerCancel = (event: PointerEvent) => { if (event.pointerId === start.pointerId) cancel() }
  const key = (event: KeyboardEvent) => { if (event.key === 'Escape') cancel() }
  const contextMenu = (event: Event) => {
    if (start.currentTarget.contains(event.target as Node)) {
      event.preventDefault()
      event.stopPropagation()
    }
  }
  doc.addEventListener('touchmove', move, { passive: false })
  doc.addEventListener('touchend', end, { passive: false })
  doc.addEventListener('touchcancel', cancel)
  doc.addEventListener('pointercancel', pointerCancel)
  doc.addEventListener('contextmenu', contextMenu, true)
  doc.addEventListener('keydown', key)
  win.addEventListener('blur', cancel)
  return cancel
}

export function reorderSessionIds(ids: string[], source: string, target: string, before: boolean): string[] {
  if (source === target || !ids.includes(source) || !ids.includes(target)) return ids
  const next = ids.filter(id => id !== source)
  next.splice(next.indexOf(target) + (before ? 0 : 1), 0, source)
  return next
}
