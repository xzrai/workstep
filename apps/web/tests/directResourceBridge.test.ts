import test from 'node:test'
import assert from 'node:assert/strict'
import { MessageChannel } from 'node:worker_threads'
import { serveDirectResource } from '../src/webrtc/directResourceBridge'

test('direct resources forward Range and deliver the first bytes before the complete body', async () => {
  const {port1,port2}=new MessageChannel()
  let range='',cancelled=false
  const upstream=new ReadableStream<Uint8Array>({pull(controller){controller.enqueue(new Uint8Array([1,2,3]))},cancel(){cancelled=true}})
  const messages: Record<string,unknown>[]=[]
  port1.on('message',value=>messages.push(value))
  try{
    await serveDirectResource(port2 as unknown as MessagePort,{path:'/api/fs/raw?path=video.mp4',range:'bytes=100-199',streaming:true},async(_path,init)=>{
      range=new Headers(init?.headers).get('Range')||''
      return new Response(upstream,{status:206,headers:{'Content-Type':'video/mp4','Content-Range':'bytes 100-199/1000','Content-Length':'100'}})
    })
    const waitFor=async(count:number)=>{for(let i=0;i<50&&messages.length<count;i++)await new Promise(r=>setTimeout(r,2));assert.equal(messages.length,count)}
    await waitFor(1)
    assert.equal(range,'bytes=100-199')
    assert.equal(messages[0].stream,true)
    assert.equal(messages[0].status,206)
    const receivedHeaders=new Headers(messages[0].headers as [string,string][])
    assert.equal(receivedHeaders.get('Content-Range'),'bytes 100-199/1000')
    assert.equal(receivedHeaders.get('Content-Length'),'100')
    port1.postMessage({type:'pull'})
    await waitFor(2)
    assert.deepEqual([...new Uint8Array(messages[1].chunk as ArrayBuffer)],[1,2,3])
    port1.postMessage({type:'cancel'})
    for(let i=0;i<50&&!cancelled;i++)await new Promise(r=>setTimeout(r,2))
    assert.equal(cancelled,true)
  }finally{port1.close();port2.close()}
})

test('an older installed worker still receives its complete static resource response',async()=>{
  const {port1,port2}=new MessageChannel()
  try{
    const received=new Promise<Record<string,unknown>>(resolve=>port1.once('message',resolve))
    await serveDirectResource(port2 as unknown as MessagePort,{path:'/assets/main.js'},async()=>new Response('module bytes'))
    const message=await received
    assert.equal(new TextDecoder().decode(message.body as ArrayBuffer),'module bytes')
    assert.equal(message.stream,undefined)
  }finally{port1.close();port2.close()}
})

for (const changed of [false, true]) {
  test(`a truncated media range ${changed ? 'rejects a changed file' : 'resumes at the next byte'}`, async () => {
    const {port1, port2} = new MessageChannel()
    const requests: Headers[] = []
    const next = () => new Promise<Record<string, unknown>>(resolve => port1.once('message', resolve))
    const pull = () => {
      const message = next()
      port1.postMessage({type:'pull'})
      return message
    }
    try {
      const start = next()
      await serveDirectResource(port2 as unknown as MessagePort,{path:'/api/fs/file?path=movie.mp4',range:'bytes=10-13',streaming:true},async(_path, init) => {
        requests.push(new Headers(init.headers))
        const first = requests.length === 1
        return new Response(new Uint8Array(first ? [1,2] : [3,4]), {status:206,headers:{
          'Content-Type':'video/mp4',
          'Content-Range':first ? 'bytes 10-13/100' : 'bytes 12-13/100',
          'Content-Length':first ? '4' : '2',
          ETag:!first && changed ? '"updated"' : '"original"',
        }})
      })
      assert.equal((await start).status,206)
      assert.deepEqual([...new Uint8Array((await pull()).chunk as ArrayBuffer)],[1,2])
      const result = await pull()
      assert.equal(requests[1]?.get('Range'),'bytes=12-13')
      assert.equal(requests[1]?.get('If-Range'),'"original"')
      if (changed) {
        assert.equal(result.error,'Direct resource interrupted')
      } else {
        assert.deepEqual([...new Uint8Array(result.chunk as ArrayBuffer)],[3,4])
        assert.equal((await pull()).done,true)
      }
    } finally { port1.close(); port2.close() }
  })
}

test('serveDirectResource pipelines batched pull credits without extra roundtrips', async () => {
  const { port1, port2 } = new MessageChannel()
  let produced = 0
  const totalChunks = 6
  const upstream = new ReadableStream<Uint8Array>({
    pull(controller) {
      if (produced < totalChunks) {
        controller.enqueue(new Uint8Array([produced, produced + 10]))
        produced += 1
      } else {
        controller.close()
      }
    },
  })
  const messages: Record<string, unknown>[] = []
  port1.on('message', value => messages.push(value))
  try {
    await serveDirectResource(
      port2 as unknown as MessagePort,
      { path: '/assets/web-bigbundle.js', streaming: true },
      async () => new Response(upstream, { status: 200, headers: { 'Content-Type': 'application/javascript' } }),
    )
    const waitFor = async (count: number) => {
      for (let i = 0; i < 100 && messages.length < count; i += 1) await new Promise(r => setTimeout(r, 2))
      assert.equal(messages.length, count)
    }
    await waitFor(1)
    assert.equal(messages[0].stream, true)

    // A single batched pull request with count=4 delivers 4 chunks immediately without waiting for 4 separate pulls.
    port1.postMessage({ type: 'pull', count: 4 })
    await waitFor(5)
    assert.deepEqual(
      messages.slice(1, 5).map(m => [...new Uint8Array(m.chunk as ArrayBuffer)]),
      [[0, 10], [1, 11], [2, 12], [3, 13]],
    )

    // Remaining 2 chunks + done arrive from one more batched pull.
    port1.postMessage({ type: 'pull', count: 4 })
    await waitFor(8)
    assert.deepEqual(
      messages.slice(5, 7).map(m => [...new Uint8Array(m.chunk as ArrayBuffer)]),
      [[4, 14], [5, 15]],
    )
    assert.equal(messages[7].done, true)
  } finally {
    port1.close()
    port2.close()
  }
})
