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
    fsApi.preview=async()=>({type,content:'',content_type:type==='video'?'video/mp4':'audio/wav',file_size:19_440_227,extension:type==='video'?'.mp4':'.wav'})
    globalThis.fetch=async input=>{if(String(input).includes('/fs/file'))mediaFetches++;return Response.json({})}
    const container=document.body.appendChild(document.createElement('div')),root=createRoot(container)
    try{
      await act(async()=>{root.render(<I18nProvider><ArtifactPreview path={`media.${type==='video'?'mp4':'wav'}`} projectId="p"/></I18nProvider>);await new Promise(r=>setTimeout(r,10))})
      assert.match(container.querySelector(type)?.getAttribute('src')||'',/^\/p2p\/device\/__host\/api\/fs\//)
      assert.equal(mediaFetches,0)
    }finally{await act(async()=>root.unmount());container.remove();fsApi.preview=original;globalThis.fetch=previousFetch;await window.happyDOM.close()}
  })
}
