import fs from 'node:fs/promises'
import path from 'node:path'
import assert from 'node:assert/strict'
import {build} from 'vite'
import {chromium} from '../../desktop/node_modules/playwright-core/index.mjs'

// Production home and input components with synthetic messages; no application server required.
const root=path.resolve(import.meta.dirname,'..')
const baseline=process.argv.includes('--baseline')
const artifacts=path.resolve(root,'../../tmp/desktop-hub-dialog',baseline?'before':'after')
const out=path.join(artifacts,'browser'),results=[]
await fs.mkdir(artifacts,{recursive:true})
await build({root,logLevel:'error',publicDir:false,build:{outDir:out,emptyOutDir:true,rolldownOptions:{input:path.join(root,'tests/fixtures/digital-person-home/index.html')}}})
const html=await fs.readFile(path.join(out,'tests/fixtures/digital-person-home/index.html'))
const browser=await chromium.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless:true,args:['--enable-unsafe-swiftshader']})
try{
 for(const [width,height] of [[320,568],[390,844],[1023,800],[1024,500],[1024,768],[1440,600],[1440,900],[1920,1080]]){
  const mobile=width<=1023
  const context=await browser.newContext({viewport:{width,height},isMobile:mobile,hasTouch:mobile,deviceScaleFactor:1})
  const page=await context.newPage(),errors=[]
  page.setDefaultTimeout(8000)
  page.on('pageerror',error=>errors.push(error.message))
  await page.route('**/*',async route=>{
   const url=new URL(route.request().url())
   if(url.hostname!=='size.invalid')return route.abort()
   if(url.pathname.startsWith('/api/'))return route.fulfill({json:{providers:[],buttons:[],runs:[],active_action_ids:[],sessions:[]}})
   if(url.pathname==='/')return route.fulfill({body:html,contentType:'text/html'})
   const file=path.resolve(out,decodeURIComponent(url.pathname).replace(/^\//,''))
   if(!file.startsWith(out+path.sep))return route.abort()
   try{return route.fulfill({body:await fs.readFile(file),contentType:{'.js':'text/javascript','.css':'text/css','.webp':'image/webp','.png':'image/png'}[path.extname(file)]||'application/octet-stream'})}catch{return route.fulfill({status:404,body:''})}
  })
  await page.goto('https://size.invalid/')
  await page.locator('.digital-home-dock-transcript').click()
  const panel=page.locator('.digital-home-chat')
  await panel.waitFor()
  await panel.evaluate(async el=>{await Promise.all(el.getAnimations().map(a=>a.finished))})
  for(const scale of [1,1.3]){
   await page.evaluate(scale=>document.documentElement.style.setProperty('--font-scale',String(scale)),scale)
   await page.evaluate(()=>window.homeFixture.setHistory(Array.from({length:30},(_,i)=>({id:'layout-'+i,role:i%2?'assistant':'user',status:'succeeded',content:'模拟长消息，用于验证消息滚动与底部输入区域。'.repeat(12)}))))
   const geometry=await panel.evaluate(el=>{
    const rect=node=>{const r=node.getBoundingClientRect();return {x:r.x,y:r.y,width:r.width,height:r.height,bottom:r.bottom}}
    const input=el.querySelector('textarea'),send=el.querySelector('.chat-input-send'),messages=el.querySelector('.home-fixture-transcript')
    const reachable=node=>{const b=node.getBoundingClientRect();return node.contains(document.elementFromPoint(b.x+b.width/2,b.y+b.height/2))}
    messages.scrollTop=messages.scrollHeight
    return {panel:rect(el),input:rect(input),send:rect(send),bottom:innerHeight-el.getBoundingClientRect().bottom,inputReachable:reachable(input),sendReachable:reachable(send),scrollable:messages.scrollHeight>messages.clientHeight,scrolled:messages.scrollTop>0}
   })
   assert.ok(geometry.inputReachable&&geometry.sendReachable,`${width}x${height}: input and send stay reachable`)
   assert.ok(geometry.scrollable&&geometry.scrolled,'long messages remain scrollable')
   assert.ok(geometry.panel.y>=0&&geometry.panel.bottom<=height&&geometry.input.bottom<=geometry.panel.bottom&&geometry.send.bottom<=geometry.panel.bottom)
   if(!mobile&&!baseline)assert.ok(Math.abs(geometry.bottom-24)<1,`desktop bottom gap is 24px, got ${geometry.bottom}`)
   await page.screenshot({path:path.join(artifacts,`dialog-${width}-${height}-${scale}.png`)})
   results.push({width,height,scale,...geometry})
  }
  await panel.getByRole('button',{name:'关闭',exact:true}).click()
  await panel.waitFor({state:'detached'})
  assert.equal(await page.locator('.digital-home-voice-dock').count(),1)
  assert.deepEqual(errors,[])
  await context.close()
 }
}finally{await browser.close()}
await fs.writeFile(path.join(artifacts,'results.json'),JSON.stringify(results,null,2))
console.log(JSON.stringify(results.map(({width,height,scale,bottom})=>({width,height,scale,bottom}))))
