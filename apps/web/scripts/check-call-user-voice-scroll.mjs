import fs from 'node:fs/promises'
import path from 'node:path'
import assert from 'node:assert/strict'
import {build} from 'vite'
import {chromium} from '../../desktop/node_modules/playwright-core/index.mjs'
const root=path.resolve(import.meta.dirname,'..'),artifacts=path.resolve(process.env.WORKSTEP_PRESENCE_ARTIFACTS ?? path.join(root,'../../tmp/call-user-voice-scroll')),out=path.join(artifacts,'browser')
await fs.mkdir(artifacts,{recursive:true})
await build({root,logLevel:'error',publicDir:false,build:{outDir:out,emptyOutDir:true,rolldownOptions:{input:path.join(root,'tests/fixtures/digital-person-home/index.html')}}})
const html=await fs.readFile(path.join(out,'tests/fixtures/digital-person-home/index.html'))
const browser=await chromium.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless:true,args:['--enable-unsafe-swiftshader','--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream']})
const context=await browser.newContext({viewport:{width:390,height:844},hasTouch:true,isMobile:true}),page=await context.newPage(),errors=[],results=[]
page.on('pageerror',e=>errors.push(e.message))
const bottom=()=>page.waitForFunction(()=>{const el=document.querySelector('.digital-home-subtitles');return el&&Math.abs(el.scrollHeight-el.clientHeight-el.scrollTop)<=1})
const frame=()=>page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))))
try{
 await page.route('**/*',async route=>{
  const url=new URL(route.request().url());if(url.hostname!=='presence.invalid')return route.abort()
  if(url.pathname.startsWith('/api/')){
   if(url.pathname.endsWith('/memory/atlas'))return route.fulfill({json:{items:[],links:[]}})
   if(url.pathname.endsWith('/activity/records'))return route.fulfill({json:{reflection_count:0,run_total:0,delegation_total:0,checking:false,delegations:[],runs:[]}})
   if(url.pathname.endsWith('/faces/catalog'))return route.fulfill({json:{revision:'fixture',settings:{enabled:false,include_people:false,show_names:false},people:[]}})
   if(url.pathname.endsWith('/affect'))return route.fulfill({json:{state:{person_id:'p',name:'会话作者',affinity:68,emotion:'calm',valence:0,arousal:0,updated_at:null,history:[]}}})
   if(url.pathname.endsWith('/assistants'))return route.fulfill({json:{assistants:[{name:'chat_session',configured:{},available_engines:[]}]}})
   return route.fulfill({json:{providers:[],buttons:[],runs:[],active_action_ids:[],sessions:[]}})
  }
  if(url.pathname==='/')return route.fulfill({body:html,contentType:'text/html'})
  const file=path.resolve(out,decodeURIComponent(url.pathname).replace(/^\//,''));if(!file.startsWith(out+path.sep))return route.abort()
  try{return route.fulfill({body:await fs.readFile(file),contentType:{'.js':'text/javascript','.css':'text/css','.webp':'image/webp','.png':'image/png'}[path.extname(file)]||'application/octet-stream'})}catch{return route.fulfill({status:404,body:''})}
 })



 for(const width of [320,390,1023,1024,1440]){
  await page.setViewportSize({width,height:900})
  await page.goto('https://presence.invalid/')
  await page.locator('.digital-home-keyboard').waitFor()
  await page.evaluate(()=>{
   window.rows=Array.from({length:20},(_,i)=>({id:'old'+i,role:i%2?'assistant':'user',content:'之前的消息。'.repeat(10),status:'succeeded'}))
   window.homeFixture.setHistory(window.rows)
  })
  await page.waitForFunction(()=>document.querySelectorAll('.digital-home-user-caption').length===10)
  await bottom();await frame()
  // Exercise the production phone/ASR hook with synthetic PCM and service text.
  await page.locator('.digital-home-end[data-action=phone]').click()
  await page.waitForFunction(()=>window.homeFixture.log.captures>0)
  await page.evaluate(()=>{window.homeFixture.sound(.15,'这是用户语音。'.repeat(30));window.homeFixture.sound(.15);window.homeFixture.sound(.15);window.homeFixture.silence(57);window.homeFixture.silence(40)})
  await page.waitForFunction(()=>window.homeFixture.log.sent.length===1&&!window.homeFixture.isRunning()&&document.querySelector('.digital-home-subtitles')?.textContent.includes('好，我来帮你整理'))
  await bottom();await frame()
  assert.match(await page.locator('.digital-home-subtitles').textContent(),/这是用户语音/)
  assert.match(await page.locator('.digital-home-subtitles').textContent(),/好，我来帮你整理/)
  // Reset to known rows after the synthetic phone reply has completed.
  await page.evaluate(()=>window.homeFixture.setHistory(window.rows))
  await bottom();await frame()
  // Reproduce dismissal/layout + append in the same task, before scroll events.
  const clamp=await page.evaluate(()=>{
   const el=document.querySelector('.digital-home-subtitles'),frame=document.querySelector('.digital-home-caption-frame')
   const before=el.scrollTop,top=frame.offsetTop
   frame.style.top=(top-80)+'px'
   const clamped=el.scrollTop
   window.rows=[...window.rows,{id:'clamp-user',role:'user',content:'布局变化后的语音。'.repeat(80)}]
   window.homeFixture.setHistory(window.rows)
   return {before,clamped}
  })
  assert.ok(clamp.clamped<clamp.before-1,'browser must actually clamp before append')
  await page.waitForFunction(()=>document.querySelectorAll('.digital-home-user-caption').length===11)
  await bottom();await frame()
  for(let i=0;i<3;i++){
   await page.evaluate(i=>{
    window.rows=[...window.rows,{id:'voice'+i,role:'user',content:'连续语音 '+i+'。'.repeat(100)},{id:'answer'+i,role:'assistant',content:'异步回复 '+i,status:'running'}]
    window.homeFixture.setHistory(window.rows)
   },i)
   await page.waitForFunction(i=>document.querySelectorAll('.digital-home-user-caption').length===12+i,i)
   await bottom();await frame()
  }
  // Long Markdown is rendered asynchronously by the production worker.
  await page.evaluate(()=>{window.rows=window.rows.map(row=>row.id==='answer2'?{...row,status:'succeeded',content:'长回复。\n\n'.repeat(500)}:row);window.homeFixture.setHistory(window.rows)})
  await page.waitForFunction(()=>document.querySelector('.digital-home-subtitles')?.textContent.includes('长回复。'))
  await bottom();await frame()
  const history=page.locator('.digital-home-subtitles')
  await history.hover();await page.mouse.wheel(0,-200)
  await page.waitForFunction(()=>{const el=document.querySelector('.digital-home-subtitles');return el.scrollHeight-el.clientHeight-el.scrollTop>100})
  await frame()
  const oldTop=await history.evaluate(el=>el.scrollTop)
  await page.evaluate(()=>{window.rows=[...window.rows,{id:'protected',role:'user',content:'查看历史时的新语音'},{id:'protected-answer',role:'assistant',content:'查看历史时的新回复',status:'succeeded'}];window.homeFixture.setHistory(window.rows)})
  await page.waitForFunction(()=>document.querySelector('.digital-home-subtitles')?.textContent.includes('查看历史时的新回复'))
  await frame()
  assert.ok(Math.abs(await history.evaluate(el=>el.scrollTop)-oldTop)<=1,'manual history browsing stays protected')
  await history.evaluate(el=>{el.scrollTop=el.scrollHeight})
  await frame()
  await page.evaluate(()=>document.querySelector('.digital-home-caption-frame').style.removeProperty('top'))
  await bottom();await frame()
  // Chromium viewport resize represents keyboard appearance/dismissal.
  await page.setViewportSize({width,height:700});await bottom();await frame()
  await page.setViewportSize({width,height:900});await bottom();await frame()
  await page.screenshot({path:path.join(artifacts,`call-${width}.png`)})
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'no horizontal overflow')
  results.push({width,clamp,phoneVoice:true,llm:true,consecutive:true,longAsyncMarkdown:true,manualHistory:true,viewportResize:true})
 }
 assert.deepEqual(errors,[])
 await fs.writeFile(path.join(artifacts,'results.json'),JSON.stringify(results,null,2))
 console.log(`Passed ${results.length} call transcript layouts`)
}finally{await context.close();await browser.close()}
