import fs from 'node:fs/promises'
import path from 'node:path'
import {execFileSync} from 'node:child_process'
import assert from 'node:assert/strict'
import {build} from 'vite'
import {chromium} from '../../desktop/node_modules/playwright-core/index.mjs'

// Isolated production Home + store + player, synthetic TTS, real Chromium PCM playback.
const root=path.resolve(import.meta.dirname,'..'),baseline=process.argv.includes('--baseline')
const evidence=path.resolve(root,'../../tmp/speech-completion'),out=path.join(evidence,baseline?'baseline':'browser')
const oldSource=baseline?execFileSync('git',['show','5707289b:apps/web/src/components/digital-person/DigitalPersonSpeech.tsx'],{cwd:root,encoding:'utf8'}):''
await build({root,logLevel:'error',publicDir:false,
 plugins:baseline?[{name:'previous-round-speech',enforce:'pre',transform(source,id){if(id===path.join(root,'src/components/digital-person/DigitalPersonSpeech.tsx'))return oldSource}}]:[],
 build:{outDir:out,emptyOutDir:true,rolldownOptions:{input:path.join(root,'tests/fixtures/digital-person-home/index.html')}}})
const html=await fs.readFile(path.join(out,'tests/fixtures/digital-person-home/index.html'))
const browser=await chromium.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless:true,args:['--enable-unsafe-swiftshader','--autoplay-policy=document-user-activation-required']})
const results=[]
try{for(const width of baseline?[390]:[320,390,1023,1024,1440]){
 const page=await browser.newPage({viewport:{width,height:900},hasTouch:width<=1023}),errors=[]
 page.on('pageerror',e=>errors.push(e.message))
 await page.addInitScript(()=>{
  window.audioAudit={sources:[],frames:[]}
  const original=AudioContext.prototype.createBufferSource
  AudioContext.prototype.createBufferSource=function(...args){
   const source=original.apply(this,args),context=this,record={start:0,end:0,stopped:false,ended:false}
   const start=source.start.bind(source),stop=source.stop.bind(source)
   source.start=(time=0)=>{record.start=time;record.end=time+source.buffer.duration/source.playbackRate.value;window.audioAudit.sources.push(record);start(time)}
   source.stop=(...args)=>{record.stopped=true;stop(...args)}
   source.addEventListener('ended',()=>{record.ended=true;record.endedAt=context.currentTime})
   return source
  }
  window.addEventListener('workstep:digital-person-output-frame',event=>window.audioAudit.frames.push(event.detail))
 })
 await page.route('**/*',async route=>{
  const url=new URL(route.request().url());if(url.hostname!=='speech.invalid')return route.abort()
  if(url.pathname.startsWith('/api/'))return route.fulfill({json:{}})
  if(url.pathname==='/')return route.fulfill({body:html,contentType:'text/html'})
  const file=path.resolve(out,url.pathname.replace(/^\//,''));if(!file.startsWith(out+path.sep))return route.abort()
  try{return route.fulfill({body:await fs.readFile(file),contentType:{'.js':'text/javascript','.css':'text/css','.png':'image/png','.webp':'image/webp'}[path.extname(file)]||'application/octet-stream'})}catch{return route.fulfill({status:404,body:''})}
 })
 try{
  await page.goto('https://speech.invalid/');const speaker=page.locator('.digital-home-speaker');await speaker.waitFor()
  const toggle=()=>width<=1023?speaker.tap():speaker.click()
  await toggle();await toggle() // unlock output with the real sound control
  await page.evaluate(()=>window.homeFixture.setAudioSeconds(1.2))
  const emit=(type,messageId,extra={})=>page.evaluate(event=>window.homeFixture.chatEvent(event),{type,messageId,...extra})
  const start=id=>emit('TEXT_MESSAGE_START',id,{role:'assistant'})
  const chunk=(id,delta)=>emit('TEXT_MESSAGE_CHUNK',id,{role:'assistant',delta})
  const end=async(id,content)=>{await emit('TEXT_MESSAGE_CONTENT',id,{content});await emit('TEXT_MESSAGE_END',id,{content,status:'succeeded'})}
  const state=()=>page.locator('.digital-home').getAttribute('data-state')
  const sourceCount=()=>page.evaluate(()=>window.audioAudit.sources.length)
  const newSource=count=>page.waitForFunction(n=>window.audioAudit.sources.length>n,count)
  const drain=()=>page.waitForFunction(()=>window.audioAudit.sources.length&&window.audioAudit.sources.every(s=>s.ended)&&!window.audioAudit.frames.at(-1)?.busy)
  await start('first');await chunk('first','\n第一句。')
  await page.waitForFunction(()=>window.homeFixture.log.playbackFrames>0)
  await chunk('first','第二句。尾巴\n')
  await end('first','第一句。第二句。尾巴')
  const afterCompletion=await page.evaluate(()=>structuredClone(window.audioAudit))
  assert.equal(afterCompletion.sources.some(s=>s.stopped),false,'LLM completion must not stop PCM sources')
  assert.equal(afterCompletion.frames.at(-1)?.busy,true)
  assert.equal(await state(),'speaking')
  await page.screenshot({path:path.join(evidence,`playing-after-end-${width}.png`)})
  await drain();assert.equal(await state(),'idle')
  const first=await page.evaluate(()=>({audio:window.audioAudit,synthesis:window.homeFixture.log.synthesis}))
  assert.equal(first.synthesis.join(''),'第一句。第二句。尾巴')
  assert.ok(first.audio.sources.every(s=>!s.stopped&&s.endedAt>=s.end-.03))
  for(let i=1;i<first.audio.sources.length;i++)assert.ok(first.audio.sources[i].start>=first.audio.sources[i-1].end-.001)
  // Voice can finish before the next LLM END; END must not replay it.
  const beforeSecond=await sourceCount()
  await start('second');await chunk('second','第二轮。');await newSource(beforeSecond);await drain()
  const secondCount=await page.evaluate(()=>window.audioAudit.sources.length)
  await end('second','第二轮。');await page.waitForTimeout(100)
  assert.equal(await page.evaluate(()=>window.audioAudit.sources.length),secondCount)
  assert.equal(await state(),'idle')
  // Explicit stop still cancels the source and discards its queued successor.
  await start('interrupted');await chunk('interrupted','主动打断。')
  await page.waitForFunction(n=>window.audioAudit.sources.length>n,secondCount)
  await chunk('interrupted','丢弃旧队列。')
  await page.locator('.digital-home-end').click()
  await end('interrupted','主动打断。丢弃旧队列。');await page.waitForTimeout(150)
  assert.equal(await page.evaluate(()=>window.audioAudit.sources.at(-1).stopped),true)
  // Replacement cancels only the previous turn; late completion cannot stop the new one.
  const beforeOld=await sourceCount()
  await start('old');await chunk('old','旧回复。');await newSource(beforeOld)
  const oldCount=await sourceCount()
  await start('new');await chunk('new','新回复。')
  await page.waitForFunction(n=>window.audioAudit.sources.length>n,oldCount)
  await end('old','旧回复。');await end('new','新回复。');await drain()
  assert.equal(await page.evaluate(()=>window.audioAudit.sources.at(-1).stopped),false)
  // Recheck sound toggles in the same turn after the previous-round fix.
  const beforeToggle=await sourceCount()
  await start('toggle');await chunk('toggle','开声。');await newSource(beforeToggle);await toggle()
  await chunk('toggle','静音。');await toggle()
  const beforeRestore=await sourceCount()
  await chunk('toggle','恢复。');await end('toggle','开声。静音。恢复。');await newSource(beforeRestore);await drain()
  assert.equal(await page.evaluate(()=>window.homeFixture.log.synthesis.at(-1)),'恢复。')
  assert.equal(await speaker.getAttribute('aria-pressed'),'true')
  await page.screenshot({path:path.join(evidence,`drained-${width}.png`)})
  assert.deepEqual(errors,[])
  results.push({width,passed:true,afterCompletion,first,...await page.evaluate(()=>({sources:window.audioAudit.sources,synthesis:window.homeFixture.log.synthesis}))})
 }catch(error){results.push({width,passed:false,error:String(error),audit:await page.evaluate(()=>window.audioAudit)});throw error}
 finally{await page.close()}
}}finally{await browser.close();await fs.writeFile(path.join(evidence,baseline?'baseline-results.json':'results.json'),JSON.stringify(results,null,2))}
console.log(results.map(({width,passed})=>({width,passed})))
