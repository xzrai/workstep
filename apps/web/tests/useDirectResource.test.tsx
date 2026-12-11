import './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { installDomEnvironment } from './helpers/domEnv'
import { clearDirectResourceCache, useDirectResource } from '../src/webrtc/useDirectResource'

function ResourceProbe({ source, id }: { source: string; id: string }) {
  const resolved = useDirectResource(source)
  return <img data-probe={id} src={resolved} alt="" />
}

test('useDirectResource deduplicates concurrent fetches and caches immutable upload blobs across mounts', async () => {
  const { window, document } = installDomEnvironment()
  window.happyDOM.setURL('https://gateway.test/p2p/device-1/')
  const previousFetch = globalThis.fetch
  let calls = 0
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })

  globalThis.fetch = async () => {
    calls++
    await gate
    return new Response(new Uint8Array([137, 80, 78, 71]), {
      status: 200,
      headers: { 'content-type': 'image/png' },
    })
  }

  const host = document.body.appendChild(document.createElement('div'))
  const root = createRoot(host)
  const uploadUrl = '/api/fs/serve/chat-session-abc123.png?project_id=p1'

  try {
    clearDirectResourceCache()
    await act(async () => {
      root.render(
        <>
          <ResourceProbe id="a" source={uploadUrl} />
          <ResourceProbe id="b" source={uploadUrl} />
        </>,
      )
    })
    assert.equal(calls, 1, 'concurrent mounts of the same URL should share one in-flight request')
    release()
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)) })
    const srcA = host.querySelector<HTMLImageElement>('img[data-probe="a"]')?.getAttribute('src')
    const srcB = host.querySelector<HTMLImageElement>('img[data-probe="b"]')?.getAttribute('src')
    assert.ok(srcA?.startsWith('blob:'))
    assert.equal(srcA, srcB)

    // Unmount both and mount a fresh viewer (e.g., ImagePreview opening a chat image): should hit cache with 0 fetches.
    await act(async () => root.render(<div />))
    await act(async () => root.render(<ResourceProbe id="c" source={uploadUrl} />))
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)) })
    assert.equal(calls, 1, 're-mounting an immutable upload URL should reuse cached blob URL')
    assert.equal(host.querySelector<HTMLImageElement>('img[data-probe="c"]')?.getAttribute('src'), srcA)

    // Clearing the cache on disconnect/reload forces a fresh fetch.
    clearDirectResourceCache()
    await act(async () => root.render(<div />))
    await act(async () => root.render(<ResourceProbe id="d" source={uploadUrl} />))
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)) })
    assert.equal(calls, 2)
  } finally {
    release?.()
    clearDirectResourceCache()
    await act(async () => root.unmount())
    globalThis.fetch = previousFetch
    await window.happyDOM.close()
  }
})

test('useDirectResource does not serve stale cached blobs for mutable workspace file paths across mounts', async () => {
  const { window, document } = installDomEnvironment()
  window.happyDOM.setURL('https://gateway.test/p2p/device-1/')
  const previousFetch = globalThis.fetch
  let calls = 0
  globalThis.fetch = async () => {
    calls++
    return new Response(new Uint8Array([calls]), {
      status: 200,
      headers: { 'content-type': 'image/png' },
    })
  }

  const host = document.body.appendChild(document.createElement('div'))
  const root = createRoot(host)
  const fileUrl = '/api/fs/file?path=tmp%2Ffinal-566.png&project_id=p1'

  try {
    clearDirectResourceCache()
    await act(async () => root.render(<ResourceProbe id="first" source={fileUrl} />))
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)) })
    assert.equal(calls, 1)

    await act(async () => root.render(<div />))
    await act(async () => root.render(<ResourceProbe id="second" source={fileUrl} />))
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)) })
    assert.equal(calls, 2, 'mutable /api/fs/file paths should re-fetch after unmount so updated files are not stale')
  } finally {
    clearDirectResourceCache()
    await act(async () => root.unmount())
    globalThis.fetch = previousFetch
    await window.happyDOM.close()
  }
})
