import fs from 'node:fs/promises'
import path from 'node:path'
import assert from 'node:assert/strict'
import {build} from 'vite'
import {chromium} from '../../desktop/node_modules/playwright-core/index.mjs'

// Real home/atlas components with isolated API data; no application server required.
const root=path.resolve(import.meta.dirname,'..')
const baseline=process.argv.includes('--baseline')
const artifacts=path.resolve(root,'../../tmp/mobile-presence-size',baseline?'before':'after')
const out=path.join(artifacts,'browser'),results=[]
await fs.mkdir(artifacts,{recursive:true})
await build({root,logLevel:'error',publicDir:false,build:{outDir:out,emptyOutDir:true,rolldownOptions:{input:path.join(root,'tests/fixtures/digital-person-home/index.html')}}})
const html=await fs.readFile(path.join(out,'tests/fixtures/digital-person-home/index.html'))
const browser=await chromium.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless:true,args:['--enable-unsafe-swiftshader']})
try{
 for(const [width,height,insets] of [
  [320,568],[320,480],[390,844],[430,932],[390,480],[844,390],[1023,800],[1024,800],[1440,1024],
  [390,844,{top:24,bottom:34,left:0,right:0}],[844,390,{top:0,bottom:16,left:44,right:44}],
 ]){
  const mobile=width<=1023,landscape=mobile&&width>=600&&height<=500
  const context=await browser.newContext({viewport:{width,height},isMobile:mobile,hasTouch:mobile,deviceScaleFactor:1})
  const page=await context.newPage(),errors=[]
  page.setDefaultTimeout(8000)
  page.on('pageerror',error=>errors.push(error.message))
  await page.route('**/*',async route=>{
   const url=new URL(route.request().url())
   if(url.hostname!=='size.invalid')return route.abort()
   if(url.pathname.endsWith('/memory/atlas'))return route.fulfill({json:{items:Array.from({length:50},(_,i)=>({id:`knowledge:${i+1}`,time:'2026-11-22',importance:.5,kind:['event','fact','preference','experience'][i%4]})),links:[]}})
   if(/\/memory\/atlas\/\d+$/.test(url.pathname))return route.fulfill({json:{summary:'用于星图操作检查的模拟数据。',sources:[]}})
   if(url.pathname.startsWith('/api/'))return route.fulfill({json:{providers:[],buttons:[],runs:[],active_action_ids:[],sessions:[]}})
   if(url.pathname==='/')return route.fulfill({body:html,contentType:'text/html'})
   const file=path.resolve(out,decodeURIComponent(url.pathname).replace(/^\//,''))
   if(!file.startsWith(out+path.sep))return route.abort()
   try{return route.fulfill({body:await fs.readFile(file),contentType:{'.js':'text/javascript','.css':'text/css','.webp':'image/webp','.png':'image/png'}[path.extname(file)]||'application/octet-stream'})}catch{return route.fulfill({status:404,body:''})}
  })
  const cdp=await context.newCDPSession(page)
  if(insets)await cdp.send('Emulation.setSafeAreaInsetsOverride',{insets})
  await page.goto('https://size.invalid/')
  await page.evaluate(()=>{document.documentElement.dataset.skinScheme='light'})
  await page.locator('.digital-presence-particles[data-frame]').waitFor()
  await page.emulateMedia({reducedMotion:'reduce'})
  for(const mode of ['home','atlas']){
   if(mode==='atlas'){
    await page.getByRole('button',{name:'记忆星图',exact:true}).click()
    await page.locator('.atlas-star').first().waitFor()
   }
   const layout=await page.evaluate(()=>{
    const box=selector=>document.querySelector(selector).getBoundingClientRect().toJSON()
    return {main:box('.digital-home-main'),stage:box('.digital-home-stage'),captions:box('.digital-home-caption-frame'),footer:box('.digital-home-footer'),overflow:document.documentElement.scrollWidth>innerWidth||document.documentElement.scrollHeight>innerHeight+1}
   })
   const axis=landscape?'width':'height',available=layout.main[axis]-(landscape?(insets?.left||0)+(insets?.right||0):0)
   const ratio=layout.stage[axis]/available
   if(mobile&&!baseline)assert.ok(Math.abs(ratio-.35)<.002,`${width}x${height} ${mode}: 35% of available ${axis}, got ${ratio}`)
   assert.equal(layout.overflow,false)
   if(mobile){
    if(landscape)assert.ok(layout.stage.right<=layout.captions.left+1)
    else assert.ok(layout.stage.bottom<=layout.captions.top+1)
    assert.ok(layout.captions.height>0&&layout.captions.bottom<=layout.footer.top+1)
    assert.ok(layout.stage.left>=(insets?.left||0)&&layout.stage.right<=width-(insets?.right||0))
    for(const selector of ['.digital-home-keyboard','.digital-home-dock-transcript','.digital-home-microphone']){
     assert.equal(await page.locator(selector).evaluate(el=>{const b=el.getBoundingClientRect();return el.contains(document.elementFromPoint(b.x+b.width/2,b.y+b.height/2))}),true,`${mode}: reachable ${selector}`)
    }
   }
   if(mode==='atlas'){
    assert.equal(await page.locator('.digital-home--atlas').evaluate(el=>getComputedStyle(el).getPropertyValue('--home-canvas').trim()),mobile?'#080812':'#090913')
    assert.equal(await page.locator('.atlas-star[data-kind="event"]').first().evaluate(el=>getComputedStyle(el).color),'rgb(174, 178, 184)')
    const sky=page.locator('.memory-atlas-sky'),bounds=await sky.boundingBox()
    const point={x:bounds.x+bounds.width*.45,y:bounds.y+bounds.height*.6}
    await cdp.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[point]})
    await cdp.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{x:point.x+30,y:point.y+10}]})
    await cdp.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]})
    await page.locator('.atlas-camera[data-adjusted="true"]').waitFor()
    for(const button of await page.locator('.atlas-camera button').all())await button.click({trial:true})
    await page.locator('.atlas-camera button').nth(1).click()
    await page.screenshot({path:path.join(artifacts,`atlas-controls-${width}x${height}${insets?'-safe':''}.png`)})
    await page.locator('.atlas-camera button').nth(2).click()
    assert.equal(await page.locator('.atlas-star').count(),50)
    assert.deepEqual(await sky.boundingBox(),bounds,'drag/zoom/reset preserves the interactive area')
    await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))))
    const target=await page.locator('.atlas-star').evaluateAll(stars=>{
     for(const star of stars){
      const b=star.getBoundingClientRect(),x=b.x+b.width/2,y=b.y+b.height/2
      if(b.width&&star.contains(document.elementFromPoint(x,y)))return {x,y}
     }
    })
    assert.ok(target,'a memory star is touchable')
    if(mobile)await page.touchscreen.tap(target.x,target.y)
    else await page.mouse.click(target.x,target.y)
    await page.locator('.atlas-detail').waitFor()
    await page.getByText('用于星图操作检查的模拟数据。',{exact:true}).waitFor()
    await page.locator('.atlas-preview-close').click()
   }else{
    await page.evaluate(()=>window.homeFixture.setHistory(Array.from({length:30},(_,i)=>({id:`long-${i}`,role:'user',content:'长历史消息检查。'.repeat(12)}))))
    const history=page.locator('.digital-home-subtitles')
    await page.waitForFunction(()=>{const el=document.querySelector('.digital-home-subtitles');return el.scrollHeight>el.clientHeight})
    await history.evaluate(el=>{el.scrollTop=0;el.dispatchEvent(new Event('scroll'))})
    assert.equal(await history.evaluate(el=>el.scrollTop),0)
   }
   await page.screenshot({path:path.join(artifacts,`${mode}-${width}x${height}${insets?'-safe':''}.png`)})
   results.push({width,height,insets,mode,axis,available,stage:layout.stage,ratio,overflow:layout.overflow})
  }
  if(mobile){
   await page.locator('.digital-home-presence-info').getByRole('button',{name:'数字中枢',exact:true}).click()
   await page.goto('https://size.invalid/?skinAvatar=1')
   await page.locator('[data-custom-avatar]').waitFor()
   const [stage,character]=await Promise.all([page.locator('.digital-home-stage').boundingBox(),page.locator('[data-custom-avatar]').boundingBox()])
   assert.ok(character.x>=stage.x&&character.y>=stage.y&&character.x+character.width<=stage.x+stage.width+1&&character.y+character.height<=stage.y+stage.height+1,'custom character stays within the stage')
   await page.screenshot({path:path.join(artifacts,`character-${width}x${height}${insets?'-safe':''}.png`)})
  }
  assert.deepEqual(errors,[])
  await cdp.detach();await context.close()
 }
 await fs.writeFile(path.join(artifacts,'results.json'),JSON.stringify(results,null,2))
 console.log(JSON.stringify({passed:true,artifacts,cases:results.length}))
}finally{await browser.close()}
