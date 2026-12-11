import {installDomEnvironment} from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import {act} from 'react'
import {createRoot} from 'react-dom/client'
import {I18nProvider,useLocaleStore} from '../src/i18n'
import PrototypeFiles from '../src/components/prototype/PrototypeFiles'
import {useProjectStore} from '../src/stores/projectStore'
import type {Project} from '../src/api/client'
import type {PrototypeState} from '../src/api/prototype'

test('prototype file tree is rooted at the active HTML directory even for legacy broad workspaces',async()=>{
  const {window}=installDomEnvironment()
  useLocaleStore.setState({locale:'zh-CN'})
  const previousFetch=globalThis.fetch
  const opened:string[]=[]
  globalThis.fetch=async(input,options)=>{
    if(String(input).includes('open-directory'))opened.push(JSON.parse(String(options?.body)).path)
    return new Response(JSON.stringify({openers:[{id:'file_manager',label:'file_manager',available:true}],path:opened.at(-1)}),{headers:{'Content-Type':'application/json'}})
  }
  useProjectStore.setState({projects:[{id:'p',name:'Project',path:'/original/project',type:'local'} as Project]})
  const container=document.body.appendChild(document.createElement('div')),root=createRoot(container)
  const files=['apps/desktop/help.html','tmp/demo/index.html','tmp/demo/detail.html','tmp/demo/assets/theme.css','tmp/demo-other/private.html','tmp/other/index.html']
  const work={id:'w',root:'.',source_root:'/original/project',status:'idle',pending:false,error:'',bytes:0,history:[],files,documents:files.filter(path=>path.endsWith('.html')).map(path=>({id:path,path}))} as PrototypeState
  const selected:string[]=[]
  let closes=0
  const render=(path:string)=>root.render(<I18nProvider><PrototypeFiles projectId="p" work={work} path={path} disabled={false} onSelect={path=>selected.push(path)} onClose={()=>closes++}/></I18nProvider>)
  try{
    await act(async()=>render('tmp/demo/index.html'))
    const open=container.querySelector<HTMLButtonElement>('button[aria-label="打开目录"]')!
    assert.ok(open,'reuses the directory opener')
    assert.ok(open.closest('.git-diff-tree-toolbar'),'directory opener shares the expand/collapse toolbar')
    assert.equal(container.querySelectorAll('.prototype-tree>.resizable-panel-handle').length,8,'file window uses all shared desktop resize handles')
    const panel=container.querySelector<HTMLElement>('.prototype-tree')!
    const toolbar=container.querySelector<HTMLElement>('.git-diff-tree-toolbar')!
    await act(async()=>{
      toolbar.querySelector('strong')!.dispatchEvent(new window.PointerEvent('pointerdown',{bubbles:true,clientX:100,clientY:100}))
      window.dispatchEvent(new window.PointerEvent('pointermove',{clientX:150,clientY:130}))
      window.dispatchEvent(new window.PointerEvent('pointerup'))
    })
    assert.equal(panel.style.position,'fixed','dragging the nested tree header moves the file window')
    const beforeWidth=parseFloat(panel.style.width)
    await act(async()=>{
      panel.querySelector('.resizable-panel-e')!.dispatchEvent(new window.PointerEvent('pointerdown',{bubbles:true,clientX:200,clientY:200}))
      window.dispatchEvent(new window.PointerEvent('pointermove',{clientX:260,clientY:200}))
      window.dispatchEvent(new window.PointerEvent('pointerup'))
    })
    assert.equal(parseFloat(panel.style.width),beforeWidth+60,'file window can be resized from its edge')

    await act(async()=>open.click())
    assert.deepEqual(opened,['/original/project/tmp/demo'],'opens current HTML parent, not workspace copy or project root')
    assert.equal(closes,0,'opening the original directory leaves the prototype file tree intact')
    assert.equal(container.querySelector('[role=treeitem][aria-expanded]')?.textContent,'assets')
    assert.deepEqual([...container.querySelectorAll<HTMLButtonElement>('[role=treeitem]:not([aria-expanded])')].map(button=>button.textContent),['theme.css','detail.html','index.html'])
    assert.ok(!container.textContent?.includes('desktop'))
    const detail=container.querySelector<HTMLButtonElement>('button[title="detail.html"]')!
    assert.ok(container.querySelector('input[aria-label="搜索文件"]'),'reuses the searchable file tree')
    assert.equal(container.querySelector<HTMLButtonElement>('[title="assets/theme.css"]')!.disabled,true,'non-HTML assets cannot switch document')
    await act(async()=>detail.click())
    assert.deepEqual(selected,['tmp/demo/detail.html'])
    assert.equal(closes,1)
    assert.equal(Boolean(container.querySelector('input[type=checkbox]')),false,'pin option is removed')
    await act(async()=>detail.click())
    assert.equal(closes,2,'every file selection closes the tree')
    const search=container.querySelector<HTMLInputElement>('input[type=search]')!
    const setter=Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value')!.set!
    await act(async()=>{setter.call(search,'index');search.dispatchEvent(new window.Event('input',{bubbles:true}))})
    assert.deepEqual([...container.querySelectorAll('[role=treeitem]:not([aria-expanded])')].map(node=>node.textContent),['index.html'],'shared search filters scoped files')
    await act(async()=>render('tmp/other/index.html'))
    assert.deepEqual([...container.querySelectorAll<HTMLButtonElement>('[role=treeitem]:not([aria-expanded])')].map(button=>button.title),['index.html'],'scope follows active file')
    await act(async()=>container.querySelector<HTMLButtonElement>('button[aria-label="打开目录"]')!.click())
    assert.equal(opened.at(-1),'/original/project/tmp/other','directory opener follows the active HTML')
    await act(async()=>render('index.html'))
    assert.ok([...container.querySelectorAll('[role=treeitem][aria-expanded]')].some(node=>node.textContent?.startsWith('apps/')),'root-level HTML uses workspace root')
    // Older state responses omit source_root; retain the open response's path.
    const legacy={...work,source_root:undefined,path:'tmp/demo/index.html'}
    await act(async()=>root.render(<I18nProvider><PrototypeFiles projectId="p" work={legacy} originalEntry="tmp/demo/index.html" path="tmp/demo/detail.html" disabled={false} onSelect={()=>{}} onClose={()=>{}}/></I18nProvider>))
    const legacyOpen=container.querySelector<HTMLButtonElement>('button[aria-label="打开目录"]')!
    assert.ok(legacyOpen,'older responses do not hide the directory opener')
    assert.equal(legacyOpen.disabled,false)
    await act(async()=>legacyOpen.click())
    assert.equal(opened.at(-1),'/original/project/tmp/demo')
    await act(async()=>root.render(<I18nProvider><PrototypeFiles projectId="p" work={{...legacy,path:'index.html'}} originalEntry="/external-data/uploads/demo/index.html" path="index.html" disabled={false} onSelect={()=>{}} onClose={()=>{}}/></I18nProvider>))
    await act(async()=>container.querySelector<HTMLButtonElement>('button[aria-label="打开目录"]')!.click())
    assert.equal(opened.at(-1),'/external-data/uploads/demo','absolute entry fallback preserves external source directories')
    await act(async()=>root.render(<I18nProvider><PrototypeFiles projectId="p" work={{...legacy,path:'index.html'}} originalEntry=".workstep/uploads/demo/index.html" path="index.html" disabled={false} onSelect={()=>{}} onClose={()=>{}}/></I18nProvider>))
    assert.equal(container.querySelector<HTMLButtonElement>('button[aria-label="打开目录"]')!.disabled,true,'unknown data-directory mappings do not open a guessed folder')

  }finally{await act(async()=>root.unmount());container.remove();globalThis.fetch=previousFetch;useProjectStore.setState({projects:[],activeProject:null});await window.happyDOM.close()}
})

test('standalone prototype files load missing project metadata and keep the opener visible',async()=>{
  const {window}=installDomEnvironment()
  useLocaleStore.setState({locale:'zh-CN'})
  const previousFetch=globalThis.fetch
  let reads=0,release=()=>{}
  const gate=new Promise<void>(resolve=>{release=resolve})
  globalThis.fetch=async input=>{
    if(String(input).includes('/project/list')){reads++;await gate;return new Response(JSON.stringify({projects:[{id:'p',name:'Project',path:'/original/project',type:'local',workflows:[]}]}),{headers:{'Content-Type':'application/json'}})}
    return new Response(JSON.stringify({openers:[]}),{headers:{'Content-Type':'application/json'}})
  }
  useProjectStore.setState({projects:[],activeProject:null})
  const container=document.body.appendChild(document.createElement('div')),root=createRoot(container)
  const work={id:'w',root:'.',source_root:'/original/project',status:'idle',pending:false,error:'',bytes:0,history:[],files:['index.html'],documents:[{id:'d',path:'index.html'}]} as PrototypeState
  try{
    await act(async()=>root.render(<I18nProvider><PrototypeFiles projectId="p" work={work} path="index.html" disabled={false} onSelect={()=>{}} onClose={()=>{}}/></I18nProvider>))
    const open=container.querySelector<HTMLButtonElement>('button[aria-label="打开目录"]')!
    assert.ok(open,'the action remains visible while project metadata is loading')
    assert.equal(open.disabled,true)
    await act(async()=>{release();await new Promise(resolve=>setTimeout(resolve,20))})
    assert.equal(open.disabled,false,'standalone preview can open the source directory without an existing global cache')
    assert.equal(reads,1)
    await act(async()=>root.render(<I18nProvider><PrototypeFiles projectId="p" work={{...work,source_root:undefined}} path="index.html" disabled={false} onSelect={()=>{}} onClose={()=>{}}/></I18nProvider>))
    assert.ok(container.querySelector('button[aria-label="打开目录"]'))
    assert.match(container.querySelector('[role=status]')?.textContent||'',/无法确定原始目录/,'unresolved directories are explained instead of silently hiding the action')
  }finally{release();await act(async()=>root.unmount());container.remove();globalThis.fetch=previousFetch;useProjectStore.setState({projects:[],activeProject:null});await window.happyDOM.close()}
})
