// Offline browser regression: page events, context actions and retained menu state.
import assert from 'node:assert/strict'
import {spawnSync} from 'node:child_process'
import fs from 'node:fs/promises'
const prepared=spawnSync('uv',['run','--no-sync','python','-c',`
import json
from pathlib import Path
from services.html_preview import issue_ticket,prepare_editor_html
source="""<!doctype html><style>body{font:16px system-ui;padding:40px}button{padding:10px}#menu{padding:20px;border:1px solid #ddd;width:240px}</style>
<button id="open" onclick="document.getElementById('menu').hidden=!document.getElementById('menu').hidden">More</button>
<div id="menu" hidden><button id="item">Session info</button></div><input id="field" aria-label="Name">
<script>window.clicks=0;document.getElementById('open').addEventListener('click',()=>clicks++);document.getElementById('item').addEventListener('mouseenter',event=>{if(!event.isTrusted)document.getElementById('item').textContent='Hovered item'});</script>"""
grant=issue_ticket(Path('/fixture/index.html'),'p',editor=True,prototype=True,interactive=True)
print(json.dumps({'html':prepare_editor_html(grant['token'],source,'index.html','http://prototype.test/preview/'),'token':grant['token']}))
`],{cwd:'../daemon',encoding:'utf8'})
assert.equal(prepared.status,0,prepared.stderr)
const fixture=JSON.parse(prepared.stdout)
const {chromium}=await import('../../desktop/node_modules/playwright-core/index.mjs')
const browser=await chromium.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless:true})
try{
 const page=await browser.newPage({viewport:{width:1100,height:700}})
 await page.addInitScript(()=>{const attach=Element.prototype.attachShadow;Element.prototype.attachShadow=function(options){return attach.call(this,this.hasAttribute('data-ws-editor-overlay')?{...options,mode:'open'}:options)}})
 await page.route('**/*',route=>route.fulfill({contentType:'text/html',body:route.request().url().endsWith('/frame')?fixture.html:'<iframe sandbox="allow-scripts" style="width:1000px;height:600px;border:0" src="/frame"></iframe><script>window.messages=[];addEventListener("message",e=>messages.push(e.data))</script>'}))
 await page.goto('http://prototype.test/host')
 await page.waitForFunction(()=>window.messages.some(m=>m.type==='ready'))
 const send=data=>page.evaluate(data=>document.querySelector('iframe').contentWindow.postMessage({source:'workstep-prototype-host',...data},'*'),data)
 const frame=page.frameLocator('iframe')
 await send({type:'mode',enabled:false})
 await frame.locator('#open').click()
 await frame.locator('#menu').waitFor({state:'visible'})
 await send({type:'mode',enabled:true})
 assert.equal(await frame.locator('#menu').isVisible(),true,'point selection keeps the open menu')
 await frame.locator('#item').click()
 await page.waitForFunction(()=>window.messages.some(m=>m.type==='select'&&m.selection.text==='Session info'))
 assert.equal(await frame.locator('#open').evaluate(()=>window.clicks),1,'selection does not run page click handlers')
 await frame.locator('#open').click({modifiers:['Alt']})
 assert.equal(await frame.locator('#menu').isVisible(),false,'Alt click runs the original click handler')
 await frame.locator('#open').click({button:'right'})
 await frame.getByRole('menuitem',{name:'Click',exact:true}).click()
 await frame.locator('#menu').waitFor({state:'visible'})
 await frame.locator('#item').click({button:'right'})
 await frame.getByRole('menuitem',{name:'Mouse enter',exact:true}).click()
 assert.equal(await frame.locator('#item').textContent(),'Hovered item','context menu dispatches the selected event')
 await frame.locator('#field').click({button:'right'})
 await frame.getByRole('menuitem',{name:'Focus',exact:true}).click()
 assert.equal(await frame.locator('#field').evaluate(el=>document.activeElement===el),true)
 await frame.locator('#item').click({button:'right'})
 await frame.getByRole('menuitem',{name:'Comment',exact:true}).click()
 await page.waitForFunction(()=>window.messages.some(m=>m.type==='select'&&m.comment&&m.selection.selector==='#item'))
 await frame.locator('#open').click({button:'right'})
 await page.keyboard.press('Escape')
 assert.equal(await frame.getByRole('menu').isVisible(),false,'Escape dismisses the event menu')
 assert.equal(await page.evaluate(()=>window.messages.filter(m=>m.type==='edit'||m.type==='delete-request'||m.type==='undo-request').length),0,'interactive bridge never requests automatic writes')
 await frame.locator('#item').click({button:'right'})
 await frame.getByRole('menuitem',{name:'Delete element',exact:true}).click()
 await page.waitForFunction(()=>window.messages.some(m=>m.type==='delete-request'&&m.selection.selector==='#item'))
 assert.equal(await frame.locator('#item').count(),1,'context deletion requests host confirmation without removing DOM')
 assert.equal(await page.evaluate(()=>window.messages.filter(m=>m.type==='edit').length),0)
 await frame.locator('#open').click({button:'right'})
 await frame.getByRole('menu').waitFor({state:'visible'})
 await frame.getByRole('menu').evaluate(el=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))))
 await fs.mkdir('../../tmp/prototype-interactions',{recursive:true})
 await frame.getByRole('menu').screenshot({path:'../../tmp/prototype-interactions/event-menu-detail.png'})
 await page.screenshot({path:'../../tmp/prototype-interactions/event-menu.png'})
 console.log('Prototype interactions: browse/select retains menu, Alt click, right-click click/enter/focus, Escape, no automatic writes passed.')
}finally{await browser.close()}
