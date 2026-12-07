// Isolated production task messages with fixture data; no application server.
// Run from project root: node apps/web/scripts/check-task-message-layout.mjs
import assert from "node:assert/strict"
import fs from "node:fs/promises"
import path from "node:path"
import { build } from "vite"
import { fileURLToPath, pathToFileURL } from "node:url"
const root = fileURLToPath(new URL("..", import.meta.url))
// Worktrees can share Web dependencies; use the corresponding desktop installation.
const dependencies = await fs.realpath(path.join(root, "node_modules"))
const { chromium } = await import(pathToFileURL(path.resolve(
  dependencies, "../../desktop/node_modules/playwright-core/index.mjs",
)).href)
const output = path.resolve(root, "../../tmp/task-message/render")
await fs.mkdir(output, {recursive:true})
const input = path.join(output,"index.html")
await fs.writeFile(input, `<html lang="zh-CN"><meta name="viewport" content="width=device-width,initial-scale=1"><body><div id="root"></div><script type="module" src="/@preview"></script></body></html>`)
const code = `
import React from "react"
import {createRoot} from "react-dom/client"
import TaskConversationMessage from "/src/components/TaskConversationMessage.tsx"
import {I18nProvider} from "/src/i18n/index.tsx"
import {useUserSettingsStore} from "/src/stores/userSettingsStore.ts"
import "/src/index.css"
import "/src/mobile.css"
import "/@preview.css"
useUserSettingsStore.setState({openMode:true})
const root=createRoot(document.getElementById("root"))
window.promptViewed=""
window.renderFixture=(status="running", missing=false, handoff=false)=>{
 window.promptViewed=""
 const message={id:"reply",role:"assistant",channel:"coordinator",step_key:"build",run_status:status,
  content:status==="succeeded" ? "执行完成，已核对消息组件。" : "",
  engine:missing?undefined:"codex",model:missing?undefined:"gpt-6.2-sol",
  started_at:new Date(Date.now()-29000).toISOString(),created_at:new Date(Date.now()-29000).toISOString(),
  ended_at:status==="running"?undefined:new Date().toISOString(),prompt:"测试提示词",
  events:missing?[]:[{type:"REASONING_MESSAGE_CHUNK",delta:"检查任务上下文及执行结果，保留思考与实时状态。",timestamp:Date.now()-2000}],
  event_detail:status==="cancelled"?{thought_characters:400,event_count:2}:undefined}
 if(handoff && status==="running") message.events.push({type:"CUSTOM",name:"workstep.coordinator_handoff"})
 if(handoff && status==="succeeded") message.event_detail={coordinator_handoff:true}
 root.render(React.createElement(I18nProvider,null,React.createElement("div",{className:"chat-history-content"},React.createElement(TaskConversationMessage,{
  message, task:{id:"fixture",engine:"claude",model:"should-not-appear",coordinator_session_id:handoff?"engine-session":undefined},steps:[{key:"build",label:"执行",color:"#8247e5",prompt:"",inputs:[],outputs:[]}],stepProgress:[],reviews:[],artifacts:[],
  latestStepMessageIds:new Map(),latestExecutionMessageIds:new Map(),locale:"zh-CN",canChat:false,onOpenArtifact:()=>{},sessionIdForStep:()=>null,stepLastRef:{current:{}},onViewingPromptChange:value=>window.promptViewed=value
 }))))
}
window.renderFixture()
`
const built=await build({root:output,configFile:false,publicDir:false,logLevel:"error",plugins:[{name:"preview",resolveId(id){if(id.startsWith("/@preview"))return "\0"+id},load(id){if(id==="\0/@preview")return code;if(id==="\0/@preview.css")return "body { overflow: auto; } #root { min-height: 100vh; padding: 16px; } .chat-history-content { width: 100%; max-width: 900px; margin: auto; }"}}],resolve:{alias:{"/src":path.join(root,"src"),react:path.join(root,"node_modules/react"),"react-dom":path.join(root,"node_modules/react-dom")}},build:{write:false,rolldownOptions:{input}}})
const files=new Map(built.output.map(file=>["/"+file.fileName,file]))
const html=built.output.find(file=>file.fileName.endsWith(".html")).source
const browser=await chromium.launch({executablePath:"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",headless:true})
const results=[]
try {
const layouts=[1,1.3].flatMap(scale=>[320,390,1023,1024,1440].map(width=>({width,scale,locale:"zh-CN"})))
layouts.push({width:320,scale:1.3,locale:"fr-FR"})
for(const {width,scale,locale} of layouts) {
const page=await browser.newPage({viewport:{width,height:800},hasTouch:width<=1023,locale})
const errors=[];page.on("pageerror",error=>errors.push(error.message))
await page.route("**/*",route=>{const url=new URL(route.request().url());if(url.hostname!=="task.invalid")return route.abort();if(url.pathname==="/")return route.fulfill({body:html,contentType:"text/html"});const file=files.get(url.pathname);return file?route.fulfill({body:file.code??file.source,contentType:file.fileName.endsWith(".css")?"text/css":"text/javascript"}):route.fulfill({status:404,body:""})})
await page.goto("https://task.invalid/")
await page.locator(".message-response-footer").waitFor()
await page.evaluate(scale=>document.documentElement.style.setProperty("--font-scale",scale),scale)
const statuses=locale==="zh-CN"
  ? ["running","succeeded","cancelled","legacy","handoff-running","handoff-succeeded"]
  : ["handoff-running","handoff-succeeded"]
for(const status of statuses) {
const handoff=status.startsWith("handoff-")
await page.evaluate(({status,handoff})=>window.renderFixture(status==="legacy"?"succeeded":status.replace("handoff-",""),status==="legacy",handoff),{status,handoff})
await page.mouse.move(0,0)
await page.evaluate(()=>document.activeElement?.blur())
await page.waitForTimeout(500)
const footer=page.locator(".message-response-footer")
await footer.waitFor()
const text=await footer.textContent()
assert.ok(!text.includes("should-not-appear"))
const idButton=page.locator(".message-meta-details .chat-message-action--id")
assert.equal(await idButton.count(),1,`${width} ${scale} ${status} message ID button`)
if(handoff && locale==="zh-CN") assert.equal(await idButton.textContent(),"会话 ID")
if(status!=="legacy")assert.match(text,/Codex CLI/)
else assert.ok(!text.includes("Codex"))
if(handoff){
  const badge=page.locator(".process-trace-session-summary .coordinator-handoff-status")
  const labels=locale==="zh-CN" ? ["正在智能交接","已智能交接"] : ["Transfert du contexte en cours","Contexte transféré"]
  assert.equal(await badge.textContent(),labels[status==="handoff-running"?0:1])
  if(locale==="zh-CN") assert.ok(await badge.locator(".message-meta-status-label").evaluate(
    element=>element.scrollWidth<=element.clientWidth+1,
  ),`${width} ${scale} ${status} badge label is visible`)
  const rowLayout=await badge.evaluate(element=>{
    const row=element.closest(".process-trace-session-summary")
    const bounds=row.getBoundingClientRect()
    const center=node=>{const rect=node.getBoundingClientRect();return rect.y+rect.height/2}
    const badgeBounds=element.getBoundingClientRect()
    const trace=row.querySelector(".process-trace-status")
    const timestamp=row.querySelector(".message-meta-details > :last-child")
    return {
      traceOffset: Math.abs(center(element)-center(trace)),
      timestampOffset: Math.abs(center(element)-center(timestamp)),
      overflow: Math.max(0,bounds.x-badgeBounds.x,badgeBounds.right-bounds.right,timestamp.getBoundingClientRect().right-bounds.right),
    }
  })
  assert.ok(Object.values(rowLayout).every(value=>value<1),
    `${width} ${scale} ${status} metadata row: ${JSON.stringify(rowLayout)}`)
}
const measure=await page.evaluate(()=>({overflow:document.documentElement.scrollWidth>innerWidth,opacity:getComputedStyle(document.querySelector(".footer-usage-summary")).opacity,buttons:[...document.querySelectorAll(".chat-message-action")].filter(e=>getComputedStyle(e).display!=="none").map(e=>({title:e.title,height:e.getBoundingClientRect().height}))}))
assert.equal(measure.overflow,false,`${width} ${status} overflow`)
assert.equal(measure.opacity,width<=1023?"1":"0")
if(width>1023){
  const summary=footer.locator(".footer-usage-summary")
  if(width===1440 && scale===1 && status==="succeeded")await page.screenshot({path:path.join(output,"desktop-hidden.png")})
  await page.locator(".chat-message-row").hover()
  await page.waitForTimeout(200)
  assert.equal(await summary.evaluate(e=>getComputedStyle(e).opacity),"1")
  if(width===1440 && scale===1 && status==="succeeded")await page.screenshot({path:path.join(output,"desktop-hover.png")})
  await page.mouse.move(0,0)
  await page.locator(".chat-message-row button:enabled").first().focus()
  await page.waitForTimeout(200)
  assert.equal(await summary.evaluate(e=>getComputedStyle(e).opacity),"1")
  await page.evaluate(()=>document.activeElement.blur())
}
if(width<=1023){const toggle=page.locator(".footer-usage-toggle");await toggle.tap();await page.waitForTimeout(200);await toggle.tap();await page.waitForTimeout(200)}
const prompt=page.getByRole("button",{name:"查看提示词",exact:true})
if(await prompt.count()){assert.equal(await prompt.evaluate(e=>{const b=e.getBoundingClientRect();return e.contains(document.elementFromPoint(b.x+b.width/2,b.y+b.height/2))}),true);await prompt.click();await page.waitForFunction(()=>window.promptViewed==="测试提示词",null,{timeout:2000})}
await page.screenshot({path:path.join(output,`${width}-${scale}-${status}${locale==="zh-CN"?"":"-"+locale}.png`)})
results.push({width,scale,locale,status,...measure})
}
assert.deepEqual(errors,[])
await page.close()
}
await fs.writeFile(path.join(output,"results.json"),JSON.stringify(results,null,2))
console.log(`Chromium: ${results.length} scenarios passed`)
}finally{await browser.close()}
