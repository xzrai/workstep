import fs from 'node:fs/promises'
import path from 'node:path'
import assert from 'node:assert/strict'
import {build} from 'vite'
import {chromium} from '../../desktop/node_modules/playwright-core/index.mjs'
const root=path.resolve(import.meta.dirname,'..'),out=path.resolve(root,'../../tmp/call-silence/browser')
await build({root,logLevel:'error',publicDir:false,build:{outDir:out,emptyOutDir:true,rolldownOptions:{input:path.join(root,'tests/fixtures/digital-person-home/index.html')}}})
const html=await fs.readFile(path.join(out,'tests/fixtures/digital-person-home/index.html'))
const browser=await chromium.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless:true,args:['--enable-unsafe-swiftshader']})
const results=[]
try{for(const width of [390,1440])for(const mode of ['silence','thinking','playback','speech','hangup','hidden']){
 const page=await browser.newPage({viewport:{width,height:900},hasTouch:width<1024}),errors=[]
 page.on('pageerror',error=>errors.push(error.message))
 await page.route('**/*',async route=>{
  const url=new URL(route.request().url());if(url.hostname!=='voice.invalid')return route.abort()
  if(url.pathname.startsWith('/api/'))return route.fulfill({json:{}})
  if(url.pathname==='/')return route.fulfill({body:html,contentType:'text/html'})
  const file=path.resolve(out,url.pathname.replace(/^\//,''));if(!file.startsWith(out+path.sep))return route.abort()
  try{return route.fulfill({body:await fs.readFile(file),contentType:{'.js':'text/javascript','.css':'text/css','.png':'image/png','.webp':'image/webp'}[path.extname(file)]||'application/octet-stream'})}catch{return route.fulfill({status:404,body:''})}
 })
 await page.clock.install()
 await page.goto('https://voice.invalid/')
 const mic=page.locator('.digital-home-microphone'),call=page.locator('.digital-home-end')
 await call.click()
 await page.waitForFunction(()=>window.homeFixture.log.captures===1)
 if(mode==='thinking')await page.evaluate(()=>window.homeFixture.setActivity('think'))
 if(mode==='playback')await page.evaluate(()=>window.homeFixture.speaking(true))
 await page.clock.fastForward(59000)
 assert.equal(await mic.getAttribute('aria-pressed'),'true',`${width}/${mode}: 59s`)
 if(mode==='speech')await page.evaluate(()=>window.homeFixture.sound(.12,'请检查明天的日程。'))
 if(mode==='hangup')await call.click()
 if(mode==='hidden')await page.evaluate(()=>{Object.defineProperty(document,'hidden',{configurable:true,value:true});document.dispatchEvent(new Event('visibilitychange'))})
 await page.clock.fastForward(1000)
 if(mode==='speech'){
  assert.equal(await mic.getAttribute('aria-pressed'),'true')
  await page.clock.fastForward(58000)
  assert.equal(await mic.getAttribute('aria-pressed'),'true')
  await page.clock.fastForward(1000)
 }
 assert.equal(await mic.getAttribute('aria-pressed'),'false',`${width}/${mode}: deadline`)
 assert.equal(await page.evaluate(()=>window.homeFixture.log.disposals),1)
 assert.equal(await page.evaluate(()=>window.homeFixture.log.stops),0,'timeout does not stop LLM')
 if(mode==='thinking')assert.equal(await page.evaluate(()=>window.homeFixture.isRunning()),true)
 if(mode==='playback')assert.equal(await page.locator('.digital-home').getAttribute('data-state'),'speaking')
 if(mode==='hangup'||mode==='hidden')assert.equal(await call.getAttribute('data-action'),'phone')
 else assert.equal(await mic.getAttribute('aria-description'),'恢复麦克风')
 await page.screenshot({path:path.resolve(out,`../${width}-${mode}.png`)})
 assert.deepEqual(errors,[])
 results.push({width,mode,passed:true});await page.close()
}await fs.writeFile(path.resolve(out,'../results.json'),JSON.stringify(results,null,2));console.log(JSON.stringify(results))}finally{await browser.close()}
