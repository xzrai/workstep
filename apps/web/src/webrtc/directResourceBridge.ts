/** Stream one authenticated peer response to its controlling resource worker. */
export async function serveDirectResource(
  port: MessagePort,
  request: { path: string; range?: string; streaming?: boolean },
  fetchResource: (path: string, init: RequestInit) => Promise<Response>,
): Promise<void> {
  const abort = new AbortController()
  let reader: ReadableStreamDefaultReader<Uint8Array> | undefined
  let reading = false, closed = false, started = false
  const close = () => {
    if (closed) return
    closed = true
    abort.abort()
    void reader?.cancel().catch(() => undefined)
    port.close()
  }
  port.onmessageerror = close
  port.onmessage = event => {
    if (event.data?.type === 'cancel') { close(); return }
    if (event.data?.type !== 'pull' || reading || closed || !reader) return
    reading = true
    void reader.read().then(({done,value}) => {
      if (closed) return
      if (done) { port.postMessage({done:true}); close(); return }
      const chunk = value.slice().buffer
      port.postMessage({chunk}, [chunk])
    }).catch(() => {
      if (!closed) port.postMessage({error:'Direct resource interrupted'})
      close()
    }).finally(() => { reading = false })
  }
  try {
    if (!request.path.startsWith('/') || request.path.startsWith('//')) throw new Error('Invalid direct resource path')
    const headers = new Headers()
    if (request.range) headers.set('Range', request.range)
    const response = await fetchResource(request.path, {headers, signal:abort.signal})
    if (closed) { void response.body?.cancel(); return }
    const hasEncoding = response.headers.has('content-encoding')
    const responseHeaders = Array.from(response.headers).filter(([name]) => {
      const lower = name.toLowerCase()
      return lower !== 'content-encoding' && (!hasEncoding || lower !== 'content-length')
    })
    // An installed older worker can remain in control while its update activates.
    if (!request.streaming) {
      const body = await response.arrayBuffer()
      if (body.byteLength > 64 * 1024 * 1024) throw new Error('Direct resource too large')
      if (!closed) port.postMessage({status:response.status, headers:responseHeaders, body}, [body])
      close()
      return
    }
    reader = response.body?.getReader()
    started = true
    port.postMessage({status:response.status, headers:responseHeaders, stream:Boolean(reader)})
    if (!reader) close()
  } catch {
    if (!closed) port.postMessage(started ? {error:'Direct resource interrupted'} : {status:503,body:'Direct resource unavailable'})
    close()
  }
}
