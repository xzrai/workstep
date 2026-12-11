import './helpers/domEnv'
import test from 'node:test'
import assert from 'node:assert/strict'
import {act} from 'react'
import {createRoot} from 'react-dom/client'
import {installDomEnvironment} from './helpers/domEnv'
import {I18nProvider} from '../src/i18n'
import {fsApi} from '../src/api/client'
import ArtifactPreview from '../src/components/ArtifactPreview'

for(const type of ['audio','video'] as const){
  test(`direct ${type} preview gives the native player a seekable URL without downloading a Blob`,async()=>{
    const {window}=installDomEnvironment()
    window.happyDOM.setURL('http://localhost/p2p/device/chat')
    Object.defineProperty(window.navigator,'serviceWorker',{configurable:true,value:{controller:{}}})
    const original=fsApi.preview,previousFetch=globalThis.fetch
    let mediaFetches=0
    fsApi.preview=async()=>({type,content:'',content_type:type==='video'?'video/mp4':'audio/wav',file_size:21 * 1024 * 1024,extension:type==='video'?'.mp4':'.wav'})
    globalThis.fetch=async input=>{if(String(input).includes('/fs/file'))mediaFetches++;return Response.json({})}
    const container=document.body.appendChild(document.createElement('div')),root=createRoot(container)
    try{
      await act(async()=>{root.render(<I18nProvider><ArtifactPreview path={`media.${type==='video'?'mp4':'wav'}`} projectId="p"/></I18nProvider>);await new Promise(r=>setTimeout(r,10))})
      assert.match(container.querySelector(type)?.getAttribute('src')||'',/^\/p2p\/device\/__host\/api\/fs\//)
      assert.equal(mediaFetches,0)
    }finally{await act(async()=>root.unmount());container.remove();fsApi.preview=original;globalThis.fetch=previousFetch;await window.happyDOM.close()}
  })
}

test('direct MP4 downloads continuously before offering playback and can retry a failed download',async()=>{
  const {window}=installDomEnvironment()
  window.happyDOM.setURL('http://localhost/p2p/device/chat')
  Object.defineProperty(window.navigator,'serviceWorker',{configurable:true,value:{controller:{}}})
  const original=fsApi.preview,previousFetch=globalThis.fetch
  const create=URL.createObjectURL,revoke=URL.revokeObjectURL
  let body!: ReadableStreamDefaultController<Uint8Array>
  const requests: Headers[]=[]
  fsApi.preview=async()=>({type:'video',content:'',content_type:'video/mp4',file_size:4,extension:'.mp4'})
  globalThis.fetch=async(input,init)=>{
    if(!String(input).includes('/fs/file'))return Response.json({})
    requests.push(new Headers(init?.headers))
    return new Response(new ReadableStream({start(controller){body=controller}}),{
      headers:{'Content-Type':'video/mp4','Content-Length':'4'},
    })
  }
  URL.createObjectURL=blob=>{assert.equal(blob.size,4);return 'blob:complete-video'}
  URL.revokeObjectURL=()=>{}
  const container=document.body.appendChild(document.createElement('div')),root=createRoot(container)
  try{
    await act(async()=>root.render(<I18nProvider><ArtifactPreview path="clip.mp4" projectId="p"/></I18nProvider>))
    assert.equal(requests.length,1)
    assert.equal(requests[0].has('Range'),false)
    assert.equal(Boolean(container.querySelector('video')),false)
    await act(async()=>{body.enqueue(new Uint8Array([1,2]))})
    assert.equal(Boolean(container.querySelector('video')),false)
    assert.match(container.querySelector('[role="status"]')?.textContent??'',/50%/)
    await act(async()=>body.close())
    assert.equal(Boolean(container.querySelector('[role="alert"]')),true)
    await act(async()=>container.querySelector<HTMLButtonElement>('[role="alert"] button')!.click())
    assert.equal(requests.length,2)
    await act(async()=>{body.enqueue(new Uint8Array([1,2,3,4]));body.close()})
    assert.equal(container.querySelector('video')?.getAttribute('src'),'blob:complete-video')
  }finally{
    await act(async()=>root.unmount());container.remove()
    fsApi.preview=original;globalThis.fetch=previousFetch
    URL.createObjectURL=create;URL.revokeObjectURL=revoke
    await window.happyDOM.close()
  }
})

test('direct video preview falls back to Blob playback on stream error',()=>assertVideoFallback('error'))
test('direct video preview falls back to Blob playback on stall before metadata',()=>assertVideoFallback('stalled'))

async function assertVideoFallback(event: 'error' | 'stalled'){
  const {window}=installDomEnvironment()
  window.happyDOM.setURL('http://localhost/p2p/device/chat')
  Object.defineProperty(window.navigator,'serviceWorker',{configurable:true,value:{controller:{}}})
  const original=fsApi.preview,previousFetch=globalThis.fetch
  const origCreateObjUrl=URL.createObjectURL,origRevokeObjUrl=URL.revokeObjectURL
  let mediaFetches=0
  fsApi.preview=async()=>({type:'video',content:'',content_type:'video/webm',file_size:1_005_339,extension:'.webm'})
  globalThis.fetch=async input=>{
    if(String(input).includes('/fs/file')){
      mediaFetches++
      return new Response(new Uint8Array([0,0,0,32]),{status:200,headers:{'Content-Type':'video/mp4'}})
    }
    return Response.json({})
  }
  URL.createObjectURL=()=>'blob:fallback-video'
  URL.revokeObjectURL=()=>{}
  const container=document.body.appendChild(document.createElement('div')),root=createRoot(container)
  try{
    await act(async()=>{root.render(<I18nProvider><ArtifactPreview path="clip.mp4" projectId="p"/></I18nProvider>);await new Promise(r=>setTimeout(r,20))})
    const video=container.querySelector('video')!
    assert.match(video.getAttribute('src')||'',/^\/p2p\/device\/__host\/api\/fs\//)
    assert.equal(mediaFetches,0)
    if(event==='stalled'){
      Object.defineProperty(video,'readyState',{configurable:true,value:1})
      await act(async()=>{video.dispatchEvent(new window.Event('stalled'))})
      assert.equal(mediaFetches,0,'buffering after metadata must keep the seekable stream')
    }
    Object.defineProperty(video,'readyState',{configurable:true,value:0})
    await act(async()=>{
      video.dispatchEvent(new window.Event(event))
      await new Promise(r=>setTimeout(r,30))
    })
    assert.equal(mediaFetches,1)
    assert.equal(container.querySelector('video')?.getAttribute('src'),'blob:fallback-video')
  }finally{
    await act(async()=>root.unmount());container.remove()
    fsApi.preview=original;globalThis.fetch=previousFetch
    URL.createObjectURL=origCreateObjUrl;URL.revokeObjectURL=origRevokeObjUrl
    await window.happyDOM.close()
  }
}
