import './helpers/domEnv'
import test from 'node:test'
import assert from 'node:assert/strict'
import {act} from 'react'
import {createRoot} from 'react-dom/client'
import {installDomEnvironment} from './helpers/domEnv'
import {I18nProvider} from '../src/i18n'
import {HtmlPreviewFrame} from '../src/components/HtmlPreviewFrame'

test('direct HTML keeps loading visible until the resource body has finished',async()=>{
  const {window}=installDomEnvironment();window.happyDOM.setURL('http://localhost/p2p/dev/')
  const previous=globalThis.fetch
  let release!:(response:Response)=>void
  globalThis.fetch=()=>new Promise(resolve=>{release=resolve})
  const container=document.body.appendChild(document.createElement('div'))
  const root=createRoot(container)
  try{
    await act(async()=>{root.render(<I18nProvider><HtmlPreviewFrame title="Prototype" src="/api/fs/html-resource/p/ticket/index.html" /></I18nProvider>)})
    assert.equal(Boolean(container.querySelector('[role=status] .spinner')),true)
    await act(async()=>{release(new Response('<h1>Ready</h1>'));await new Promise(resolve=>setTimeout(resolve,10))})
    assert.equal(Boolean(container.querySelector('[role=status]')),false)
    assert.match(container.querySelector('iframe')?.getAttribute('srcdoc')||'',/Ready/)
  }finally{await act(async()=>root.unmount());container.remove();globalThis.fetch=previous;await window.happyDOM.close()}
})
