import fs from 'node:fs/promises'
import path from 'node:path'
import assert from 'node:assert/strict'
import {build} from 'vite'
import {chromium} from '../../desktop/node_modules/playwright-core/index.mjs'
const root=path.resolve(import.meta.dirname,'..'),artifacts=path.resolve(process.env.WORKSTEP_PRESENCE_ARTIFACTS ?? path.join(root,'../../tmp/digital-history-dates')),out=path.join(artifacts,'browser')
await fs.mkdir(artifacts,{recursive:true})
await build({root,logLevel:'error',publicDir:false,build:{outDir:out,emptyOutDir:true,rolldownOptions:{input:path.join(root,'tests/fixtures/digital-person-home/index.html')}}})
const html=await fs.readFile(path.join(out,'tests/fixtures/digital-person-home/index.html'))
const browser=await chromium.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless:true,args:['--enable-unsafe-swiftshader','--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream']})
const context=await browser.newContext({viewport:{width:390,height:844},timezoneId:'Asia/Shanghai'}),page=await context.newPage(),errors=[],results=[]
page.on('pageerror',e=>errors.push(e.message))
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

 await page.addInitScript(()=>{Date.now=()=>new Date('2026-08-12T04:00:00Z').getTime()})
 for(const locale of ['zh-CN','en-US'])for(const scale of [1,1.3])for(const width of [320,390,1023,1024,1440]){
  await page.setViewportSize({width,height:900});await page.goto('https://presence.invalid/')
  await page.locator('.digital-home-keyboard').waitFor()
  await page.evaluate(({locale,scale})=>{
   window.homeFixture.setLocale(locale)
   document.documentElement.style.setProperty('--font-scale',String(scale))
   window.homeFixture.setHistory([
    ...['2026-08-12T02:00:00Z','2026-08-11T02:00:00Z','2026-08-09T02:00:00Z','2026-07-20T02:00:00Z'].flatMap((created_at,i)=>[
     {id:`u${i}`,role:'user',content:'消息 '+i,created_at},
     {id:`a${i}`,role:'assistant',status:'succeeded',content:'回复 '+i,created_at},
    ]),
    {id:'invalid',role:'user',content:'无效时间',created_at:'invalid'},
    {id:'missing',role:'assistant',status:'succeeded',content:'缺失时间'},
   ])
  },{locale,scale})
  const dates=page.locator('.digital-home-caption-date')
  await dates.first().waitFor()
  assert.equal(await dates.count(),8)
  // Check every row while it is visible, including its desktop hover actions.
  for(const row of await page.locator('.digital-home-reply-actions').all()){
   await row.scrollIntoViewIfNeeded();await row.hover()
   const geometry=await row.evaluate(el=>{
    const box=e=>{const r=e.getBoundingClientRect();return {x:r.x,y:r.y,right:r.right,bottom:r.bottom,width:r.width,height:r.height}}
    return {row:box(el),date:el.querySelector('time')?box(el.querySelector('time')):null,
     controls:el.querySelector('.digital-home-caption-controls')?box(el.querySelector('.digital-home-caption-controls')):null,
     buttons:[...el.querySelectorAll('button')].map(e=>({...box(e),padding:getComputedStyle(e).padding,svg:box(e.querySelector('svg'))})),
     opacity:el.querySelector('time')?getComputedStyle(el.querySelector('time')).opacity:null}
   })
   if(geometry.date){
    assert.equal(geometry.opacity,'1')
    assert.ok(geometry.date.x>=geometry.row.x-1&&geometry.date.right<=geometry.row.right+1)
    assert.ok(Math.abs(geometry.date.right-geometry.row.right)<1)
    if(geometry.controls){
     const a=geometry.controls,b=geometry.date
     assert.ok(a.right<=b.x,'controls and date must not overlap')
     assert.ok(Math.abs((a.y+a.bottom)/2-(b.y+b.bottom)/2)<1,'date stays on the operation line')
     assert.ok(a.x>=geometry.row.x-1&&a.right<=geometry.row.right+1)
    }
   }
   for(const b of geometry.buttons){assert.ok(b.width>=24&&b.height>=24);assert.equal(b.svg.width,14);assert.equal(b.svg.height,14)}
  }
  const labels=await dates.allTextContents()
  assert.deepEqual(labels,locale==='zh-CN'?['今天 10:00:00','今天 10:00:00','周二 10:00:00','周二 10:00:00','上周日 10:00:00','上周日 10:00:00','2026-07-20 10:00:00','2026-07-20 10:00:00']:['today 10:00:00','today 10:00:00','Tue 10:00:00','Tue 10:00:00','last week Sun 10:00:00','last week Sun 10:00:00','2026-07-20 10:00:00','2026-07-20 10:00:00'])
  await page.locator('.digital-home-subtitles').evaluate(el=>{el.scrollTop=0})
  await page.locator('.digital-home-caption-controls').first().hover()
  await page.screenshot({path:path.join(artifacts,`dates-${locale}-${width}-${scale}.png`)})
  await dates.last().scrollIntoViewIfNeeded()
  await page.locator('.digital-home-caption-controls').nth(3).hover()
  await page.screenshot({path:path.join(artifacts,`older-${locale}-${width}-${scale}.png`)})
  results.push({locale,scale,width,labels})
 }
 assert.deepEqual(errors,[])
 await fs.writeFile(path.join(artifacts,'results.json'),JSON.stringify(results,null,2))
 console.log(`Passed ${results.length} viewport/date layouts`)
}finally{await context.close();await browser.close()}
