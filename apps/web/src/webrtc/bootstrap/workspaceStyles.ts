export interface WorkspaceHeadLinkSpec {
  rel: string
  href: string
  media: string
}

export function collectWorkspaceHeadLinks(
  documentSource: Pick<Document, 'querySelectorAll'>,
  entrySrc: string,
): WorkspaceHeadLinkSpec[] {
  const result: WorkspaceHeadLinkSpec[] = []
  const seenPreloads = new Set<string>()
  for (const link of documentSource.querySelectorAll<HTMLLinkElement>('link[rel=stylesheet],link[rel=icon],link[rel=modulepreload]')) {
    const href = link.getAttribute('href')
    if (!href) continue
    const rel = link.rel
    if (rel === 'modulepreload') {
      if (seenPreloads.has(href)) continue
      seenPreloads.add(href)
    }
    result.push({ rel, href, media: rel === 'stylesheet' ? link.media : '' })
  }
  if (entrySrc && !seenPreloads.has(entrySrc)) {
    result.push({ rel: 'modulepreload', href: entrySrc, media: '' })
  }
  return result
}

export function waitForStylesheets(links: EventTarget[], signal: AbortSignal, errorMessage: string) {
  const listeners = new AbortController()
  return new Promise<void>((resolve, reject) => {
    const abort = () => reject(new DOMException('Aborted', 'AbortError'))
    if (signal.aborted) return abort()
    if (!links.length) return resolve()
    const options = { once: true, signal: listeners.signal }
    signal.addEventListener('abort', abort, options)
    let remaining = links.length
    for (const link of links) {
      link.addEventListener('load', () => { if (--remaining === 0) resolve() }, options)
      link.addEventListener('error', () => reject(new Error(errorMessage)), options)
    }
  }).finally(() => listeners.abort())
}
