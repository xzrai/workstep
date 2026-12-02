import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import vm from 'node:vm'
import { MessageChannel } from 'node:worker_threads'
import { serveDirectResource } from '../src/webrtc/directResourceBridge'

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
