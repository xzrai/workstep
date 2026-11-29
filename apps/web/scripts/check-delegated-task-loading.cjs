// Production activity drawer/timeline, synthetic records and controlled task responses; no app server.
const {buildSync}=require('esbuild');
const {chromium}=require('../../desktop/node_modules/playwright-core');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const output=path.resolve(__dirname,'../../../tmp/delegated-task-loading');
fs.mkdirSync(output,{recursive:true});
buildSync({stdin:{contents:`
 import React from 'react';import {createRoot} from 'react-dom/client';import {MemoryRouter,useLocation} from 'react-router-dom';
 import {I18nProvider} from './src/i18n';import {useProjectStore} from './src/stores/projectStore';import {taskApi} from './src/api/client';
 import Drawer from './src/components/digital-person/DigitalPersonActivityDrawer';
 import Timeline from './src/components/digital-person/DigitalPersonDelegationTimeline';
 import './src/index.css';import './src/mobile.css';import './src/components/digital-person/DigitalPersonHome.css';
 window.calls=0;window.delay=0;window.fail=false;
 useProjectStore.setState({projects:[{id:'target',name:'开发项目',workflows:[]}]});
 taskApi.get=async()=>{window.calls++;await new Promise(resolve=>setTimeout(resolve,window.delay));if(window.fail)throw Error('任务已删除');return {id:'task'}};
 const items=['短标题','长标题文字与LongTaskTitle'.repeat(12),'执行中的委派'].map((title,i)=>({id:String(i),title,task_id:'task',project_id:'target',session_id:'',instruction:title,status:i===2?'running':'completed',created_at:'2026-11-29T09:47:00+08:00'}));
 function App(){window.route=useLocation().pathname;return <div className="digital-home"><Drawer available onOpen={()=>{}}><aside className="digital-home-context"><header className="digital-home-activity-header"><h2>动态</h2></header><Timeline items={items} viewedResults={{}} loading={false} pageError={false} canLoadMore={false} onLoadMore={()=>{}} onOpen={()=>{}}/></aside></Drawer></div>}
 createRoot(document.getElementById('root')).render(<MemoryRouter><I18nProvider><App/></I18nProvider></MemoryRouter>);
`,loader:'tsx',resolveDir:path.resolve(__dirname,'..')},bundle:true,outfile:path.join(output,'fixture.js'),format:'iife',jsx:'automatic'});
(async()=>{
 const browser=await chromium.launch({channel:'chrome',headless:true});const results=[];
 try{for(const width of [320,390,1023,1024,1440])for(const scale of [1,1.5]){
  const page=await browser.newPage({viewport:{width,height:800},hasTouch:width<=1023});
  try{
   await page.route('http://delegated.test/**',route=>route.fulfill({contentType:'text/html',body:'<html><head><meta name="viewport" content="width=device-width,initial-scale=1"></head><body><div id="root"></div></body></html>'}));
   await page.goto('http://delegated.test');await page.addStyleTag({path:path.join(output,'fixture.css')});await page.addScriptTag({path:path.join(output,'fixture.js')});
   await page.evaluate(scale=>document.documentElement.style.setProperty('--font-scale',String(scale)),scale);
   if(width<=1023)await page.locator('.digital-home-activity-entry').tap();
   const rows=page.locator('.digital-home-work-summary');await rows.first().waitFor();
   // Observe every frame so even a brief spinner in the fast path is detected.
   await page.evaluate(()=>{window.seen=false;window.observer=new MutationObserver(()=>{window.seen ||= !!document.querySelector('.digital-home-work-summary>.spinner')});window.observer.observe(document.body,{subtree:true,childList:true})});
   const tap=async row=>width<=1023?row.tap():row.click();
   await tap(rows.first());await page.waitForFunction(()=>window.calls===1&& !document.querySelector('.digital-home-work-summary').disabled);await page.waitForTimeout(250);
   assert.equal(await page.evaluate(()=>window.seen),false,'fast response flashed spinner');
   for(const index of [0,1]){
    await page.evaluate(()=>{window.delay=1000;window.fail=true});const row=rows.nth(index);
    const before=await row.locator('.digital-home-event-heading').boundingBox();await tap(row);
    assert.equal(await row.isDisabled(),true);
    await page.waitForTimeout(80);assert.equal(await row.locator(':scope>.spinner').count(),0);
    await row.locator(':scope>.spinner').waitFor();
    const counts=await page.evaluate(()=>window.calls);await row.evaluate(el=>{el.click();el.click()});assert.equal(await page.evaluate(()=>window.calls),counts);
    const samples=[];
    for(let frame=0;frame<6;frame++){
     samples.push(await row.locator(':scope>.spinner').evaluate(el=>{const s=getComputedStyle(el),r=el.getBoundingClientRect();return {w:el.offsetWidth,h:el.offsetHeight,rw:r.width,rh:r.height,animation:s.animationName,flex:s.flexGrow}}));
     await page.waitForTimeout(50);
    }
    for(const s of samples){assert.equal(s.w,12);assert.equal(s.h,12);assert.ok(Math.abs(s.rw-s.rh)<.05);assert.equal(s.flex,'0');assert.equal(s.animation,'task-status-spin')}
    const during=await row.locator('.digital-home-event-heading').boundingBox();assert.ok(Math.abs(before.x-during.x)<.1,'loading moved text');assert.equal(before.width,during.width);
    if(index===1)await page.screenshot({path:path.join(output,`${width}-${scale}-loading.png`)});
    await page.waitForFunction(index=>!document.querySelectorAll('.digital-home-work-summary')[index].disabled,index);
    assert.equal(await row.locator(':scope>.spinner').count(),0);assert.ok(await page.locator('[role="alert"]').count()>0);
   }
   const metrics=await page.evaluate(()=>({overflow:document.documentElement.scrollWidth>innerWidth,tapHighlight:getComputedStyle(document.querySelector('.digital-home-work-summary')).webkitTapHighlightColor,running:!!document.querySelector('.digital-home-event-meta .task-status-spinner')}));
   assert.equal(metrics.overflow,false);assert.equal(metrics.running,true);assert.equal(metrics.tapHighlight,'rgba(0, 0, 0, 0)');
   await page.screenshot({path:path.join(output,`${width}-${scale}-error.png`)});results.push({width,scale,...metrics});
  }finally{await page.close()}
 }}finally{await browser.close()}
 fs.writeFileSync(path.join(output,'results.json'),JSON.stringify(results,null,2));console.log(JSON.stringify(results));
})().catch(error=>{console.error(error);process.exitCode=1});
