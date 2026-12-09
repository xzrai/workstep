const MEDIA_READ_TIMEOUT_MS = 8000

function resumableMediaRange(response: Response) {
  if (response.status !== 206 || response.headers.has('content-encoding')
    || !/^(audio|video)\//i.test(response.headers.get('content-type') ?? '')) return
  const etag = response.headers.get('etag')
  const range = /^bytes (\d+)-(\d+)\/(\d+)$/.exec(response.headers.get('content-range') ?? '')
  if (!etag?.startsWith('"') || !range) return
  const [start, end, total] = range.slice(1).map(Number)
  if (![start, end, total].every(Number.isSafeInteger) || start > end || end >= total) return
  return {start, end, total, etag}
}

async function readMediaChunk(reader: ReadableStreamDefaultReader<Uint8Array>) {
  let timer: ReturnType<typeof setTimeout> | undefined
  try {
    return await Promise.race([
      reader.read(),
      new Promise<never>((_, reject) => {
        timer = setTimeout(() => reject(new Error('Direct media read stalled')), MEDIA_READ_TIMEOUT_MS)
      }),
    ])
  } finally {
    clearTimeout(timer)
  }
}

/** Stream one authenticated peer response to its controlling resource worker. */
export async function serveDirectResource(
  port: MessagePort,
  request: { path: string; range?: string; streaming?: boolean },
  fetchResource: (path: string, init: RequestInit) => Promise<Response>,
): Promise<void> {
  const abort = new AbortController()
  let reader: ReadableStreamDefaultReader<Uint8Array> | undefined
  let mediaRange: ReturnType<typeof resumableMediaRange>
  let offset = 0, retried = false
  let reading = false, closed = false, started = false
  let credits = 0
  const close = () => {
    if (closed) return
    closed = true
    credits = 0
    abort.abort()
    void reader?.cancel().catch(() => undefined)
    port.close()
  }
  const drain = async () => {
    if (reading || closed || !reader || credits <= 0) return
    reading = true
    try {
      while (!closed && reader && credits > 0) {
        credits -= 1
        const value = await read(reader)
        if (closed) return
        if (!value) { port.postMessage({done:true}); close(); return }
        const chunk = value.slice().buffer
        port.postMessage({chunk}, [chunk])
      }
    } catch {
      if (!closed) port.postMessage({error:'Direct resource interrupted'})
      close()
    } finally {
      reading = false
      if (!closed && reader && credits > 0) void drain()
    }
  }
  const read = async (body: ReadableStreamDefaultReader<Uint8Array>): Promise<Uint8Array | undefined> => {
    if (!mediaRange) return (await body.read()).value
    const {end, total, etag} = mediaRange
    if (offset > end) return
    try {
      const {done, value} = await readMediaChunk(body)
      if (done) throw new Error('Direct media range ended early')
      if (value.byteLength > end - offset + 1) throw new Error('Direct media range exceeded its length')
      offset += value.byteLength
      return value
    } catch (error) {
      if (closed || retried) throw error
      retried = true
      // Stop the stalled body before requesting the remaining bytes of the same file.
      void body.cancel().catch(() => undefined)
      const response = await fetchResource(request.path, {
        headers: new Headers({Range:`bytes=${offset}-${end}`, 'If-Range':etag}),
        signal: abort.signal,
      })
      const remaining = resumableMediaRange(response)
      if (closed || !response.body || remaining?.start !== offset || remaining.end !== end
        || remaining.total !== total || remaining.etag !== etag) {
        void response.body?.cancel().catch(() => undefined)
        throw new Error('Direct media range unavailable')
      }
      reader = response.body.getReader()
      return read(reader)
    }
  }
  port.onmessageerror = close
  port.onmessage = event => {
    if (event.data?.type === 'cancel') { close(); return }
    if (event.data?.type !== 'pull' || closed || !reader) return
    const rawCount = event.data.count
    const grant = typeof rawCount === 'number' && Number.isSafeInteger(rawCount) && rawCount > 0
      ? Math.min(32, rawCount)
      : 1
    credits = Math.min(32, credits + grant)
    void drain()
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
    mediaRange = request.range ? resumableMediaRange(response) : undefined
    offset = mediaRange?.start ?? 0
    started = true
    port.postMessage({status:response.status, headers:responseHeaders, stream:Boolean(reader)})
    if (!reader) close()
  } catch {
    if (!closed) port.postMessage(started ? {error:'Direct resource interrupted'} : {status:503,body:'Direct resource unavailable'})
    close()
  }
}
