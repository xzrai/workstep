import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import vm from 'node:vm'
import { MessageChannel } from 'node:worker_threads'
import { serveDirectResource } from '../src/webrtc/directResourceBridge'
import { describeDirectPath } from '../src/webrtc/directMode'
import { formatTemplate, resolveBootstrapLocale, selectBootstrapMessages } from '../src/webrtc/bootstrap/i18n'
import { zhCN } from '../src/i18n/locales/zh-CN'

test('resource worker isolates devices and keeps signaling/bootstrap outside the direct route',()=>{
  const context=vm.createContext({URL,self:{addEventListener(){}}})
  vm.runInContext(readFileSync(new URL('../src/webrtc/bootstrap/worker.js',import.meta.url),'utf8'),context)
  const route=(value:string,client='https://gateway.test/p2p/device/chat')=>context.directRoute(value,client)
  assert.equal(route('https://gateway.test/p2p/device/__host/assets/main-abcd1234.js').path,'/assets/main-abcd1234.js')
  assert.equal(route('https://gateway.test/assets/main-abcd1234.js').key,'https://gateway.test/p2p/device/__host/assets/main-abcd1234.js')
  assert.notEqual(route('https://gateway.test/assets/main-abcd1234.js').key,route('https://gateway.test/assets/main-abcd1234.js','https://gateway.test/p2p/another/').key)
  for(const path of ['/api/webrtc/config','/p2p/rtc-worker.js','/p2p-bootstrap/bootstrap.js'])assert.equal(route('https://gateway.test'+path),null)
  assert.equal(route('https://outside.test/assets/main.js'),null)
  assert.equal(route('https://gateway.test/assets/main.js','https://gateway.test/admin'),null)
})

test('resource worker streams partial responses and cancels upstream when the player seeks',async()=>{
  let listener!: (event: unknown)=>void, range='', cancelled=false
  const client={type:'window',url:'https://gateway.test/p2p/device/chat',postMessage(data: {path:string;range?:string},ports: MessagePort[]){
    void serveDirectResource(ports[0],data,async(_path,init)=>{
      range=new Headers(init.headers).get('range')||''
      return new Response(new ReadableStream<Uint8Array>({pull(c){c.enqueue(new Uint8Array([4,5,6]))},cancel(){cancelled=true}}),{status:206,headers:{'Content-Range':'bytes 10-12/100','Content-Type':'video/mp4'}})
    })
  }}
  const context=vm.createContext({URL,Response,ReadableStream,Uint8Array,MessageChannel,setTimeout,clearTimeout,
    self:{addEventListener(type:string,callback:typeof listener){if(type==='fetch')listener=callback},clients:{get:async()=>client}}})
  vm.runInContext(readFileSync(new URL('../src/webrtc/bootstrap/worker.js',import.meta.url),'utf8'),context)
  let response!:Promise<Response>
  listener({request:new Request('https://gateway.test/p2p/device/__host/api/fs/file?path=movie.mp4',{headers:{Range:'bytes=10-12'}}),clientId:'client',respondWith(value:Promise<Response>){response=value}})
  const result=await response
  assert.equal(result.status,206)
  assert.equal(range,'bytes=10-12')
  assert.equal(result.headers.get('Content-Range'),'bytes 10-12/100')
  const reader=result.body!.getReader()
  assert.deepEqual([...(await reader.read()).value!],[4,5,6])
  await reader.cancel()
  for(let i=0;i<50&&!cancelled;i++)await new Promise(r=>setTimeout(r,2))
  assert.equal(cancelled,true)
})

test('resource worker caches p2p navigation shell and falls back cleanly when gateway stalls',async()=>{
  let listener!: (event: unknown)=>void
  const store=new Map<string,Response>()
  const cache={
    async match(key:string){ return store.get(key)?.clone() },
    async put(key:string,value:Response){ store.set(key,value.clone()) },
    async keys(){ return [...store.keys()].map(url=>({url})) },
    async delete(key:{url:string}){ store.delete(key.url) },
  }
  let fetchMode:'fast'|'stall'='fast', fetchCalls=0
  const fakeFetch=async(req:Request)=>{
    fetchCalls++
    const url=typeof req==='string'?req:req.url
    if(fetchMode==='stall') return await new Promise<Response>(()=>{})
    if(url.includes('/p2p-bootstrap/bootstrap.js')){
      return new Response('/* bootstrap */',{status:200,headers:{'Content-Type':'application/javascript'}})
    }
    return new Response('<!doctype html><div id="root"></div>',{status:200,headers:{'Content-Type':'text/html'}})
  }
  const origSetTimeout=setTimeout
  const fastTimeout=(fn:()=>void,ms:number)=>origSetTimeout(fn,Math.min(ms,20))
  const context=vm.createContext({
    URL,Response,Request,Headers,setTimeout:fastTimeout,clearTimeout,
    fetch:fakeFetch,
    caches:{ open:async()=>cache },
    self:{
      location:{origin:'https://gateway.test'},
      addEventListener(type:string,callback:typeof listener){ if(type==='fetch') listener=callback },
      clients:{ get:async()=>null },
    },
  })
  vm.runInContext(readFileSync(new URL('../src/webrtc/bootstrap/worker.js',import.meta.url),'utf8'),context)

  // 1. Cold navigation populates shell cache
  let resPromise!:Promise<Response>
  listener({request:{method:'GET',mode:'navigate',url:'https://gateway.test/p2p/dev-1/chat?session=s1'},clientId:'',respondWith(p:Promise<Response>){resPromise=p}})
  const first=await resPromise
  assert.equal(first.status,200)
  assert.match(await first.text(),/id="root"/)
  // Cache key must not store device/session URLs
  assert.equal([...store.keys()].some(k=>k.includes('session=s1')||k.includes('dev-1')),false)

  // 2. Versioned bootstrap asset is cached and served cache-first on second load
  let assetPromise!:Promise<Response>
  listener({request:{method:'GET',mode:'cors',url:'https://gateway.test/p2p-bootstrap/bootstrap.js?v=abc123def456'},clientId:'c1',respondWith(p:Promise<Response>){assetPromise=p}})
  assert.equal(await (await assetPromise).text(),'/* bootstrap */')
  const callsBeforeSecondAsset=fetchCalls
  listener({request:{method:'GET',mode:'cors',url:'https://gateway.test/p2p-bootstrap/bootstrap.js?v=abc123def456'},clientId:'c1',respondWith(p:Promise<Response>){assetPromise=p}})
  assert.equal(await (await assetPromise).text(),'/* bootstrap */')
  assert.equal(fetchCalls,callsBeforeSecondAsset)

  // 3. When gateway stalls on cold return, navigation falls back to cached shell instead of hanging
  fetchMode='stall'
  let stalledPromise!:Promise<Response>
  listener({request:{method:'GET',mode:'navigate',url:'https://gateway.test/p2p/dev-1/chat?session=s2'},clientId:'',respondWith(p:Promise<Response>){stalledPromise=p}})
  const fallback=await stalledPromise
  assert.equal(fallback.status,200)
  assert.match(await fallback.text(),/id="root"/)
})

test('describeDirectPath formats winning path labels for the workspace loading step',()=>{
  assert.equal(describeDirectPath({transportMode:'udp-multi'},zhCN.webrtcP2p),'UDP 多端口')
  assert.equal(describeDirectPath({transportMode:'webrtc',addressFamily:'ipv6'},zhCN.webrtcP2p),'V6 直连')
  assert.equal(describeDirectPath({transportMode:'webrtc',addressFamily:'ipv4',testedPath:'lan'},zhCN.webrtcP2p),'局域网直连')
  assert.equal(describeDirectPath({transportMode:'webrtc',addressFamily:'ipv4'},zhCN.webrtcP2p),'V4 直连')
  assert.equal(describeDirectPath({},zhCN.webrtcP2p),'直连')
})

test('resource worker normalizes retry namespace /__host/__rN/ to canonical daemon path and streams without blocking on cache.put',async()=>{
  let listener!: (event: unknown)=>void
  const store=new Map<string,Response>()
  let releaseStream!: ()=>void
  let cachePutResolved=false
  const waitUntilPromises: Promise<unknown>[]=[]
  const cache={
    async match(key:string){ return store.get(key)?.clone() },
    async put(key:string,value:Response){
      // Drain the cloned stream just like real CacheStorage.put()
      const text=await value.text()
      store.set(key,new Response(text,{status:value.status,headers:value.headers}))
      cachePutResolved=true
    },
    async keys(){ return [...store.keys()].map(url=>({url})) },
    async delete(key:{url:string}){ store.delete(key.url) },
  }
  const requestedPaths: string[]=[]
  const client={type:'window',url:'https://gateway.test/p2p/device/chat',postMessage(data: {path:string;range?:string},ports: MessagePort[]){
    requestedPaths.push(data.path)
    void serveDirectResource(ports[0],data,async()=>{
      let sent=false
      return new Response(new ReadableStream<Uint8Array>({
        async pull(controller){
          if(!sent){
            sent=true
            controller.enqueue(new TextEncoder().encode('export const ok=1;'))
            return
          }
          await new Promise<void>(resolve=>{ releaseStream=resolve })
          controller.close()
        },
      }),{status:200,headers:{'Content-Type':'application/javascript'}})
    })
  }}
  const context=vm.createContext({URL,Response,ReadableStream,Uint8Array,MessageChannel,setTimeout,clearTimeout,
    caches:{ open:async()=>cache },
    self:{addEventListener(type:string,callback:typeof listener){if(type==='fetch')listener=callback},clients:{get:async()=>client}}})
  vm.runInContext(readFileSync(new URL('../src/webrtc/bootstrap/worker.js',import.meta.url),'utf8'),context)

  // 1. Retry prefix /__r2/ maps to canonical daemon path + cache key, and bypasses stale cache.
  const retryRoute=context.directRoute('https://gateway.test/p2p/device/__host/__r2/assets/web-abcdefgh.js','https://gateway.test/p2p/device/chat')
  assert.equal(retryRoute.path,'/assets/web-abcdefgh.js')
  assert.equal(retryRoute.key,'https://gateway.test/p2p/device/__host/assets/web-abcdefgh.js')
  assert.equal(retryRoute.bypassCache,true)

  // 2. Streaming cacheable asset returns Response headers immediately without waiting for cache.put to drain.
  let responsePromise!: Promise<Response>
  listener({
    request:new Request('https://gateway.test/p2p/device/__host/__r2/assets/web-abcdefgh.js'),
    clientId:'client',
    respondWith(value:Promise<Response>){ responsePromise=value },
    waitUntil(p:Promise<unknown>){ waitUntilPromises.push(p) },
  })
  const res=await responsePromise
  assert.equal(res.status,200)
  assert.equal(cachePutResolved,false,'respondWith must resolve before full body finishes caching')
  assert.deepEqual(requestedPaths,['/assets/web-abcdefgh.js'])
  const reader=res.body!.getReader()
  const firstChunk=await reader.read()
  assert.equal(new TextDecoder().decode(firstChunk.value),'export const ok=1;')
  releaseStream()
  assert.equal((await reader.read()).done,true)
  await Promise.all(waitUntilPromises)
  assert.equal(cachePutResolved,true)
})

test('resource worker routes /__host/ media Range requests even with empty clientId and keeps SW alive until stream ends',async()=>{
  let listener!: (event: unknown)=>void
  let releaseChunk!: ()=>void
  let streamFinished=false
  const waitUntilPromises: Promise<unknown>[]=[]
  const windowClient={type:'window',url:'https://gateway.test/p2p/dev-video/chat',postMessage(data: {path:string;range?:string},ports: MessagePort[]){
    void serveDirectResource(ports[0],data,async()=>{
      let step=0
      return new Response(new ReadableStream<Uint8Array>({
        async pull(controller){
          if(step===0){ step=1; controller.enqueue(new Uint8Array([1,2,3,4])); return }
          await new Promise<void>(resolve=>{ releaseChunk=resolve })
          controller.close()
        },
      }),{status:206,headers:{'Content-Type':'video/mp4','Content-Range':'bytes 262144-262147/1005339','Content-Length':'4'}})
    })
  }}
  const context=vm.createContext({URL,Response,ReadableStream,Uint8Array,MessageChannel,setTimeout,clearTimeout,
    self:{
      location:{origin:'https://gateway.test'},
      addEventListener(type:string,callback:typeof listener){if(type==='fetch')listener=callback},
      clients:{
        get:async()=>undefined,
        matchAll:async()=>[windowClient],
      },
    },
  })
  vm.runInContext(readFileSync(new URL('../src/webrtc/bootstrap/worker.js',import.meta.url),'utf8'),context)

  let responsePromise!: Promise<Response>
  listener({
    request:new Request('https://gateway.test/p2p/dev-video/__host/api/fs/file?path=demo.mp4',{headers:{Range:'bytes=262144-'}}),
    clientId:'',
    respondWith(p:Promise<Response>){ responsePromise=p },
    waitUntil(p:Promise<unknown>){ waitUntilPromises.push(p.then(()=>{ streamFinished=true })) },
  })
  const res=await responsePromise
  assert.equal(res.status,206)
  assert.equal(res.headers.get('Content-Length'),'4')
  assert.ok(waitUntilPromises.length>=1,'must call event.waitUntil to keep SW alive while streaming media')
  assert.equal(streamFinished,false)
  const reader=res.body!.getReader()
  assert.deepEqual([...(await reader.read()).value!],[1,2,3,4])
  releaseChunk()
  assert.equal((await reader.read()).done,true)
  await Promise.all(waitUntilPromises)
  assert.equal(streamFinished,true)
})

test('resolveBootstrapLocale matches main workbench priority and handles storage, navigator, and RTL',()=>{
  const memory=(value:string|null)=>({getItem(key:string){return key==='workstep.locale'?value:null}})
  assert.equal(resolveBootstrapLocale({storage:memory(JSON.stringify({state:{locale:'ja-JP'}})),navigatorLanguage:'en-US'}),'ja-JP')
  assert.equal(resolveBootstrapLocale({storage:memory(JSON.stringify({state:{locale:'custom',language:{manifest:{fallback_locale:'fr-FR'}}}})),navigatorLanguage:'zh-CN'}),'fr-FR')
  assert.equal(resolveBootstrapLocale({storage:memory('{broken-json'),navigatorLanguage:'zh-HK'}),'zh-TW')
  assert.equal(resolveBootstrapLocale({storage:memory(null),navigatorLanguage:'zh-CN'}),'zh-CN')
  assert.equal(resolveBootstrapLocale({storage:memory(null),navigatorLanguage:'ja'}),'ja-JP')
  assert.equal(resolveBootstrapLocale({storage:memory(null),navigatorLanguage:'fr-CA'}),'fr-FR')
  assert.equal(resolveBootstrapLocale({storage:memory(null),navigatorLanguage:'de-AT'}),'de-DE')
  assert.equal(resolveBootstrapLocale({storage:memory(null),navigatorLanguage:'ar-SA'}),'ar')
  assert.equal(resolveBootstrapLocale({storage:memory(null),navigatorLanguage:'es-ES'}),'en-US')
  assert.equal(resolveBootstrapLocale({storage:memory(null),navigatorLanguage:null}),'zh-CN')

  const doc={documentElement:{lang:'',dir:''}} as unknown as Document
  const catalog={'zh-CN':'zh','en-US':'en','zh-TW':'tw','ja-JP':'ja','fr-FR':'fr','de-DE':'de','ar':'ar'}
  const arSelected=selectBootstrapMessages(catalog,{storage:memory(null),navigatorLanguage:'ar-EG',doc})
  assert.equal(arSelected.locale,'ar')
  assert.equal(arSelected.messages,'ar')
  assert.equal(doc.documentElement.lang,'ar')
  assert.equal(doc.documentElement.dir,'rtl')

  const enSelected=selectBootstrapMessages(catalog,{storage:memory(JSON.stringify({state:{locale:'en-US'}})),navigatorLanguage:'zh-CN',doc})
  assert.equal(enSelected.locale,'en-US')
  assert.equal(enSelected.messages,'en')
  assert.equal(doc.documentElement.lang,'en-US')
  assert.equal(doc.documentElement.dir,'ltr')

  assert.equal(formatTemplate('Failed ({status})',{status:503}),'Failed (503)')
})

test('workspace entry waits for every stylesheet and releases failed or cancelled loads', async () => {
  const { waitForStylesheets } = await import('../src/webrtc/bootstrap/workspaceStyles')
  const first = new EventTarget()
  const second = new EventTarget()
  const controller = new AbortController()
  let ready = false
  const pending = waitForStylesheets([first, second], controller.signal, 'style failed').then(() => { ready = true })
  second.dispatchEvent(new Event('load'))
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(ready, false)
  first.dispatchEvent(new Event('load'))
  await pending
  assert.equal(ready, true)
  const failure = waitForStylesheets([first], controller.signal, 'style failed')
  first.dispatchEvent(new Event('error'))
  await assert.rejects(failure, /style failed/)
  const cancelled = waitForStylesheets([second], controller.signal, 'style failed')
  controller.abort()
  await assert.rejects(cancelled, { name: 'AbortError' })
})

test('resource worker pipelines batched pull credits for non-Range bundles while keeping Range streams unbatched', async () => {
  let listener!: (event: unknown) => void
  const pullCounts: number[] = []
  const client = {
    type: 'window',
    url: 'https://gateway.test/p2p/device/chat',
    postMessage(data: { path: string; range?: string; streaming?: boolean }, ports: MessagePort[]) {
      const port = ports[0] as unknown as MessagePort & { on?: (ev: string, fn: (d: Record<string, unknown>) => void) => void }
      port.on?.('message', (msg) => {
        if (msg?.type === 'pull') pullCounts.push(Number(msg.count ?? 1))
      })
      let idx = 0
      void serveDirectResource(ports[0], data, async () => new Response(new ReadableStream<Uint8Array>({
        pull(controller) {
          if (idx < 20) {
            controller.enqueue(new Uint8Array([idx]))
            idx += 1
          } else {
            controller.close()
          }
        },
      }), { status: 200, headers: { 'Content-Type': 'application/javascript' } }))
    },
  }
  const context = vm.createContext({
    URL, Response, ReadableStream, Uint8Array, MessageChannel, setTimeout, clearTimeout,
    caches: { open: async () => null },
    self: { addEventListener(type: string, callback: typeof listener) { if (type === 'fetch') listener = callback }, clients: { get: async () => client } },
  })
  vm.runInContext(readFileSync(new URL('../src/webrtc/bootstrap/worker.js', import.meta.url), 'utf8'), context)

  let response!: Promise<Response>
  listener({
    request: new Request('https://gateway.test/p2p/device/__host/assets/web-12345678.js'),
    clientId: 'client',
    respondWith(value: Promise<Response>) { response = value },
  })
  const result = await response
  const bytes = new Uint8Array(await result.arrayBuffer())
  assert.deepEqual([...bytes], Array.from({ length: 20 }, (_, i) => i))
  assert.ok(pullCounts.length <= 6, `expected batched pull messages (<=6) for 20 chunks, got ${pullCounts.length}: ${JSON.stringify(pullCounts)}`)
  assert.ok(pullCounts[0] >= 8, `expected initial pull window >= 8, got ${pullCounts[0]}`)

  // Range media requests stay unbatched (window=1) to preserve tight seek/cancel backpressure.
  pullCounts.length = 0
  let rangeRes!: Promise<Response>
  listener({
    request: new Request('https://gateway.test/p2p/device/__host/api/fs/file?path=clip.mp4', { headers: { Range: 'bytes=0-19' } }),
    clientId: 'client',
    respondWith(value: Promise<Response>) { rangeRes = value },
  })
  const rangeBytes = new Uint8Array(await (await rangeRes).arrayBuffer())
  assert.equal(rangeBytes.byteLength, 20)
  assert.ok(pullCounts.every(c => c === 1), `expected Range pulls to remain unbatched (1), got ${JSON.stringify(pullCounts)}`)
})

test('collectWorkspaceHeadLinks preserves stylesheets, icons, and modulepreloads plus entry script preload without duplicates', async () => {
  const { installDomEnvironment } = await import('./helpers/domEnv')
  const { window } = installDomEnvironment()
  try {
    const doc = new window.DOMParser().parseFromString(`<!doctype html><html><head>
      <link rel="icon" href="/favicon.svg" />
      <link rel="modulepreload" href="/assets/rolldown-runtime-12345678.js" />
      <link rel="modulepreload" href="/assets/web-abcdef12.js" />
      <link rel="stylesheet" href="/assets/web-11223344.css" media="screen" />
    </head></html>`, 'text/html')
    const { collectWorkspaceHeadLinks } = await import('../src/webrtc/bootstrap/workspaceStyles')
    const links = collectWorkspaceHeadLinks(doc, '/assets/index-99887766.js')
    assert.deepEqual(links, [
      { rel: 'icon', href: '/favicon.svg', media: '' },
      { rel: 'modulepreload', href: '/assets/rolldown-runtime-12345678.js', media: '' },
      { rel: 'modulepreload', href: '/assets/web-abcdef12.js', media: '' },
      { rel: 'stylesheet', href: '/assets/web-11223344.css', media: 'screen' },
      { rel: 'modulepreload', href: '/assets/index-99887766.js', media: '' },
    ])
  } finally {
    await window.happyDOM.close()
  }
})
