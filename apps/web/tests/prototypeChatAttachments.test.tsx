import {installDomEnvironment} from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import {act} from 'react'
import {createRoot} from 'react-dom/client'
import {I18nProvider,useLocaleStore} from '../src/i18n'
import {fsApi} from '../src/api/client'
import PrototypeChat from '../src/components/prototype/PrototypeChat'
import {usePrototypeStore} from '../src/stores/prototypeStore'

test('prototype assistant pastes images with a valid upload prefix and reports upload failures',async()=>{
  const {window}=installDomEnvironment()
  useLocaleStore.setState({locale:'zh-CN'})
  const previousFetch=globalThis.fetch,previousUpload=fsApi.uploadImage
  const prefixes:string[]=[]
  let fail=false
  globalThis.fetch=async input=>new Response(JSON.stringify(String(input).includes('/history')?{session_id:'prototype:attachment',messages:[]}:{assistants:[],providers:[]}),{headers:{'Content-Type':'application/json'}})
  fsApi.uploadImage=async(_file,project,prefix)=>{
    assert.equal(project,'p');prefixes.push(prefix||'')
    if(!/^[A-Za-z0-9_-]{1,32}$/.test(prefix||''))throw new Error('Invalid upload prefix')
    if(fail)throw new Error('Image upload unavailable')
    return {url:'.workstep/uploads/prototype-shot.png',filename:'prototype-shot.png',size:3}
  }
  const container=document.body.appendChild(document.createElement('div')),root=createRoot(container)
  const paste=async()=>{
    const event=new window.Event('paste',{bubbles:true,cancelable:true})
    Object.defineProperty(event,'clipboardData',{value:{items:[{kind:'file',getAsFile:()=>new window.File(['png'],'shot.png',{type:'image/png'})}]}})
    await act(async()=>{container.querySelectorAll('textarea').item(container.querySelectorAll('textarea').length-1).dispatchEvent(event);await Promise.resolve();await Promise.resolve()})
    assert.equal(event.defaultPrevented,true)
  }
  try{
    await act(async()=>{root.render(<I18nProvider><PrototypeChat projectId="p" workspaceId={'a'.repeat(32)} path="tmp/设计稿/index.html" selection={null} comment={null} onCommentSent={()=>{}} onCommentFailed={()=>{}} onTurnFinished={()=>{}} disabled={false}/></I18nProvider>);await new Promise(resolve=>setTimeout(resolve,20))})
    await paste()
    assert.match(prefixes[0],/^[A-Za-z0-9_-]{1,32}$/,'HTML paths must not be used as upload filename prefixes')
    assert.equal(container.querySelectorAll('.chat-input-image-block').length,1,'shared composer inserts the uploaded image')
    fail=true
    await paste()
    assert.match(container.textContent||'',/Image upload unavailable/,'upload errors are visible and existing draft images are retained')
    assert.equal(container.querySelectorAll('.chat-input-image-block').length,1)
  }finally{
    await act(async()=>root.unmount());container.remove();globalThis.fetch=previousFetch;fsApi.uploadImage=previousUpload;usePrototypeStore.setState({sessions:{}});await window.happyDOM.close()
  }
})
