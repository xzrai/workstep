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
