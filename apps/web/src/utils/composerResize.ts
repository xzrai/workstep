/* ══════════════════════════════════════════
   Composer auto-resize helper.

   The chat composer grows its textareas to fit
   the content. Measuring with height:auto
   momentarily collapses the content, which makes
   the browser clamp the scrollable container's
   scrollTop to 0 — visible as the composer jumping
   to the top while typing. Both offsets are
   captured and restored so typing (including IME
   composition) never moves the scrollbar.

    The textarea never grows past the composer's
    visible editor area: beyond that limit it scrolls
    internally, so pasted drafts or restored large
    values cannot balloon into a huge layout that
    makes every keystroke expensive.
   ══════════════════════════════════════════ */

/** Selector of the composer's scrollable body. */
export const COMPOSER_EDITOR_SELECTOR = '.chat-input-editor'

function editorContentHeight(scroller: HTMLElement): number {
  const style = scroller.ownerDocument?.defaultView?.getComputedStyle(scroller)
  const padding = (parseFloat(style?.paddingTop ?? '') || 0) + (parseFloat(style?.paddingBottom ?? '') || 0)
  return Math.max(0, (scroller.clientHeight || 0) - padding)
}

/** Resize `element` to its content while preserving the composer scroll offset. */
export function resizeComposerTextarea(element: HTMLTextAreaElement | null) {
  if (!element) return
  const scroller = element.closest<HTMLElement>(COMPOSER_EDITOR_SELECTOR)
  const scrollerTop = scroller?.scrollTop ?? 0
  const elementTop = element.scrollTop
  element.style.height = 'auto'
  const limit = scroller ? editorContentHeight(scroller) : 0
  const height = limit > 0 ? Math.min(element.scrollHeight, limit) : element.scrollHeight
  element.style.height = `${height}px`
  element.scrollTop = elementTop
  if (scroller) scroller.scrollTop = scrollerTop
}
