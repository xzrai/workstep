// Bundle the real React file window and exercise native pointer events offline.
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import path from 'node:path'
import {build} from 'vite'
const task=path.resolve('../../tmp/prototype-files-window'),out=path.join(task,'browser')
await fs.mkdir(task,{recursive:true})
const src=path.resolve('src')
await fs.writeFile(path.join(task,'fixture.tsx'),`
import React from ${JSON.stringify(path.resolve('node_modules/react/index.js'))}
import {createRoot} from ${JSON.stringify(path.resolve('node_modules/react-dom/client.js'))}
import {I18nProvider,useLocaleStore} from ${JSON.stringify(src+'/i18n/index.tsx')}
import {useProjectStore} from ${JSON.stringify(src+'/stores/projectStore.ts')}
import PrototypeFiles from ${JSON.stringify(src+'/components/prototype/PrototypeFiles.tsx')}
import ResizablePanel from ${JSON.stringify(src+'/components/ResizablePanel.tsx')}
import ${JSON.stringify(src+'/index.css')}
import ${JSON.stringify(src+'/components/prototype/PrototypeEditor.css')}
window.opened=[]
window.fetch=async(input,options)=>{if(String(input).includes('open-directory'))window.opened.push(JSON.parse(options.body).path);return new Response(JSON.stringify({openers:[{id:'file_manager',label:'file_manager',available:true}],path:window.opened.at(-1)}),{headers:{'Content-Type':'application/json'}})}
useLocaleStore.setState({locale:'zh-CN'})
useProjectStore.setState({projects:[{id:'p',name:'Demo',path:'/fixture',type:'local',workflows:[]}]})
const work={id:'w',root:'.',source_root:'/fixture',status:'idle',pending:false,error:'',bytes:0,history:[],files:['index.html','prototype.html'],documents:[{id:'a',path:'index.html'},{id:'b',path:'prototype.html'}]}
createRoot(document.getElementById('root')).render(<I18nProvider><div className="prototype-backdrop"><ResizablePanel className="prototype-editor"><div className="prototype-files-anchor"><PrototypeFiles projectId="p" work={work} path="prototype.html" disabled={false} onSelect={()=>{}} onClose={()=>{}}/></div></ResizablePanel></div></I18nProvider>)
`)
await build({configFile:false,logLevel:'error',define:{'process.env.NODE_ENV':JSON.stringify('production')},resolve:{alias:{react:path.resolve('node_modules/react'),'react-dom':path.resolve('node_modules/react-dom')}},build:{outDir:out,emptyOutDir:false,minify:false,lib:{entry:path.join(task,'fixture.tsx'),formats:['es'],fileName:()=> 'fixture.js'},cssCodeSplit:false}})
const {chromium}=await import('../../desktop/node_modules/playwright-core/index.mjs')
const browser=await chromium.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless:true})
try{
 const page=await browser.newPage({viewport:{width:1440,height:900}})
 page.setDefaultTimeout(8000)
 page.on('pageerror',error=>console.log('Fixture browser error: '+error.message))
 await page.route('**/*',async route=>{
  const url=new URL(route.request().url())
  if(url.pathname.endsWith('.js'))return route.fulfill({contentType:'text/javascript',body:await fs.readFile(path.join(out,path.basename(url.pathname)),'utf8')})
  if(url.pathname==='/fixture.css')return route.fulfill({contentType:'text/css',body:await fs.readFile(out+'/web.css','utf8')})
  return route.fulfill({contentType:'text/html; charset=utf-8',body:'<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/fixture.css"><div id="root"></div><script type="module" src="/fixture.js"></script>'})
 })
 await page.goto('http://localhost/prototype-files-fixture')
 const panel=page.locator('.prototype-tree'),open=panel.getByRole('button',{name:'打开目录',exact:true})
 await open.waitFor()
 const toolbar=panel.locator('.git-diff-tree-toolbar')
 const checkLeftAlignment=async()=>{
  const geometry=await toolbar.evaluate(el=>{
   const title=el.querySelector('strong'),actions=el.querySelector('.git-diff-tree-header-actions')
   const titleText=document.createRange()
   titleText.selectNodeContents(title)
   const style=getComputedStyle(el)
   return {
    gap:actions.getBoundingClientRect().left-titleText.getBoundingClientRect().right,
    expectedGap:parseFloat(style.columnGap),
    rightGap:el.getBoundingClientRect().right-el.lastElementChild.getBoundingClientRect().right,
    expectedRightGap:parseFloat(style.paddingRight),
   }
  })
  assert.ok(Math.abs(geometry.gap-geometry.expectedGap)<1,'directory opener sits directly after the file count')
  assert.ok(Math.abs(geometry.rightGap-geometry.expectedRightGap)<1,'expand/collapse controls stay at the right edge')
 }
 await checkLeftAlignment()
 const positions=await toolbar.evaluate(el=>[el.querySelector('strong'),...el.querySelectorAll('button')].map(item=>{const r=item.getBoundingClientRect();return r.y+r.height/2}))
 assert.ok(Math.max(...positions)-Math.min(...positions)<2,'title, directory opener and expand/collapse controls share one row')
 assert.equal(await panel.locator(':scope > .resizable-panel-handle').count(),8)
 const outerBefore=await page.locator('.prototype-editor').boundingBox()
 const before=await panel.boundingBox(),corner=await panel.locator(':scope > .resizable-panel-se').boundingBox()
 await page.mouse.move(corner.x+corner.width/2,corner.y+corner.height/2);await page.mouse.down();await page.mouse.move(corner.x+corner.width/2+80,corner.y+corner.height/2+60,{steps:8});await page.mouse.up()
 const resized=await panel.boundingBox()
 assert.ok(Math.abs(resized.width-before.width-80)<2&&Math.abs(resized.height-before.height-60)<2,'corner dragging resizes the actual React file window')
 await checkLeftAlignment()
 const title=await toolbar.locator('strong').boundingBox()
 await page.mouse.move(title.x+title.width/2,title.y+title.height/2);await page.mouse.down();await page.mouse.move(title.x+title.width/2+70,title.y+title.height/2+40,{steps:8});await page.mouse.up()
 const moved=await panel.boundingBox()
 assert.ok(Math.abs(moved.x-resized.x-70)<2&&Math.abs(moved.y-resized.y-40)<2,'dragging the title moves only the file window')
 assert.deepEqual(await page.locator('.prototype-editor').boundingBox(),outerBefore,'nested file window gestures do not move or resize the editor')
 await open.click()
 assert.deepEqual(await page.evaluate(()=>window.opened),['/fixture'])
 assert.deepEqual(await panel.boundingBox(),moved,'directory controls do not drag the window')
 await page.screenshot({path:task+'/desktop.png'})
 for(const width of [1024,1023]){
  await page.setViewportSize({width,height:844})
  await page.reload()
  await open.waitFor()
  await checkLeftAlignment()
 }
 await page.setViewportSize({width:390,height:844})
 await page.reload()
 await open.waitFor()
 assert.equal(await panel.locator(':scope > .resizable-panel-handle').count(),0,'compact views omit desktop drag handles')
 const narrow=await panel.boundingBox()
 assert.ok(narrow.x>=0&&narrow.x+narrow.width<=390)
 const compactPositions=await toolbar.evaluate(el=>[el.querySelector('strong'),...el.querySelectorAll('button')].map(item=>{const r=item.getBoundingClientRect();return r.y+r.height/2}))
 assert.ok(Math.max(...compactPositions)-Math.min(...compactPositions)<2,'compact layout retains the same toolbar row')
 await checkLeftAlignment()
 await page.screenshot({path:task+'/mobile.png'})
 await page.setViewportSize({width:320,height:844})
 const smallest=await panel.boundingBox()
 assert.ok(smallest.x+smallest.width<=320)
 const smallestPositions=await toolbar.evaluate(el=>[el.querySelector('strong'),...el.querySelectorAll('button')].map(item=>{const r=item.getBoundingClientRect();return r.y+r.height/2}))
 assert.ok(Math.max(...smallestPositions)-Math.min(...smallestPositions)<2,'320px view keeps all header actions aligned')
 await checkLeftAlignment()
 console.log('File window: shared toolbar alignment, real corner resize, title move, opener action and compact bounds passed.')
}finally{await browser.close()}
