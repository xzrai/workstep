// Capture the production app against the isolated live daemon. Credentials enter via stdin only.
import { spawn } from 'node:child_process'
import fs from 'node:fs/promises'
import path from 'node:path'
import assert from 'node:assert/strict'

let input = ''
for await (const chunk of process.stdin) input += chunk
const options = JSON.parse(input)
const output = path.resolve(options.output)
await fs.mkdir(output, { recursive: true })
const browser = spawn(process.env.CHROME_BINARY || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  ['--headless', '--disable-gpu', '--no-first-run', `--user-data-dir=${path.join(output, `browser-profile-${options.name}-${process.pid}`)}`, '--remote-debugging-pipe'],
  { stdio: ['ignore', 'ignore', 'pipe', 'pipe', 'pipe'] })
browser.stderr.resume()
let sequence = 0, buffer = ''
const pending = new Map()
browser.stdio[4].on('data', data => {
  buffer += data
  let end
  while ((end = buffer.indexOf('\0')) >= 0) {
    const message = JSON.parse(buffer.slice(0, end)); buffer = buffer.slice(end + 1)
    if (message.id) { pending.get(message.id)?.(message); pending.delete(message.id) }
  }
})
const call = async (method, params = {}, sessionId) => {
  const result = await new Promise((resolve, reject) => {
    const id = ++sequence
    const timeout = setTimeout(() => { pending.delete(id); reject(new Error(`CDP timeout: ${method}`)) }, 10000)
    pending.set(id, value => { clearTimeout(timeout); resolve(value) })
    browser.stdio[3].write(JSON.stringify({ id, method, params, sessionId }) + '\0')
  })
  assert.ok(!result.error, JSON.stringify(result.error)); return result.result
}
const deadline = setTimeout(() => browser.kill(), options.direct || options.browserChecks ? 110000 : 45000)
try {
  const { targetId } = await call('Target.createTarget', { url: 'about:blank' })
  const { sessionId } = await call('Target.attachToTarget', { targetId, flatten: true })
  await call('Network.enable', {}, sessionId)
  await call('Network.setExtraHTTPHeaders', { headers: options.headers || {} }, sessionId)
  await call('Page.enable', {}, sessionId)
  if (options.browserChecks) {
    await call('Page.addScriptToEvaluateOnNewDocument', { source: `(() => {
      const original = window.fetch; window.__historyFault = {failed:0, recovered:0};
      window.fetch = async function(input, init) {
        const url = typeof input === 'string' ? input : input.url;
        if (url.includes('/api/task/${options.taskId}/history')) {
          if (!window.__historyFault.failed) { window.__historyFault.failed++; return new Response('{"detail":"Acceptance client fault"}', {status:503,headers:{'content-type':'application/json'}}); }
          const response = await original.call(this,input,init); if(response.ok) window.__historyFault.recovered++; return response;
        }
        return original.call(this,input,init);
      };
    })()` }, sessionId)
  }
  await call('Page.addScriptToEvaluateOnNewDocument', { source: `window.__acceptanceDocumentId=Date.now()+':'+Math.random();localStorage.setItem('workstep:onboarding:v1', JSON.stringify({status:'dismissed',currentStep:'provider'}))` }, sessionId)
  if (options.direct) {
    await call('Page.addScriptToEvaluateOnNewDocument', { source:
      `sessionStorage.setItem(${JSON.stringify('workstep-webrtc-pair-key:' + options.direct.deviceId)},${JSON.stringify(options.direct.pairKey)});localStorage.setItem(${JSON.stringify('workstep:p2p-mode:' + options.direct.deviceId)},'webrtc')` }, sessionId)
  }
  await call('Emulation.setDeviceMetricsOverride', { width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false }, sessionId)
  await call('Page.navigate', { url: options.url }, sessionId)
  let body = ''
  for (let retry = 0; retry < (options.direct ? 200 : 80); retry++) {
    await call('Runtime.evaluate', { expression: `(() => {
      const dialog = [...document.querySelectorAll('[role="dialog"]')].find(el => el.textContent.includes('欢迎使用 WorkStep'));
      if (!dialog) return;
      const input = dialog.querySelector('input');
      if (input && !input.value) { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, 'WorkflowAcceptance'); input.dispatchEvent(new Event('input', {bubbles:true})); }
      const button = [...dialog.querySelectorAll('button')].find(el => el.textContent.trim() === '直接进入');
      if (button && !button.disabled) button.click();
    })()` }, sessionId)
    const { result } = await call('Runtime.evaluate', { expression: 'document.body?.innerText || ""', returnByValue: true }, sessionId)
    body = result.value
    if ((options.taskId ? body.includes(options.taskId) : body.includes('流程引擎真实验收')) && !body.includes('欢迎使用 WorkStep')) break
    await new Promise(resolve => setTimeout(resolve, 250))
  }
  assert.ok(options.taskId ? body.includes(options.taskId) : body.includes('流程引擎真实验收'), 'Expected report/task was not rendered')
  assert.ok(!body.includes('欢迎使用 WorkStep'), 'Onboarding is obscuring the actual task')
  let browserEvidence
  if (options.browserChecks) {
    const evaluate = async (expression, target=sessionId) => (await call('Runtime.evaluate', {expression, awaitPromise:true, returnByValue:true}, target)).result.value
    const waitText = async (text, target=sessionId) => {
      for(let i=0;i<240;i++) {
        if(await evaluate(`document.body.innerText.includes(${JSON.stringify(text)})`,target)) return
        await new Promise(resolve=>setTimeout(resolve,250))
      }
      throw new Error('Product page did not render expected original/receipt: '+text)
    }
    const {original, content, expected, projectId} = options.browserChecks
    await waitText(original)
    const fault = await evaluate('window.__historyFault')
    assert.equal(fault.failed,1); assert.ok(fault.recovered>=1,'Actual history hook never retried the failed request')
    const previousDocument=await evaluate('window.__acceptanceDocumentId')
    await call('Page.reload', {ignoreCache:true}, sessionId)
    let reloaded=false
    for(let i=0;i<80;i++) {
      const current=await evaluate('window.__acceptanceDocumentId')
      if(current && current!==previousDocument) {reloaded=true;break}
      await new Promise(resolve=>setTimeout(resolve,100))
    }
    assert.ok(reloaded,'Browser did not finish navigating to a new document after reload')
    await waitText(original)
    const second = await call('Target.createTarget', {url:'about:blank'})
    const attached = await call('Target.attachToTarget',{targetId:second.targetId,flatten:true})
    await call('Network.enable',{},attached.sessionId)
    await call('Network.setExtraHTTPHeaders',{headers:options.headers},attached.sessionId)
    await call('Page.enable',{},attached.sessionId)
    await call('Page.navigate',{url:options.url},attached.sessionId)
    await waitText(original,attached.sessionId)
    const accepted = await evaluate(`fetch(${JSON.stringify(`/api/task/${options.taskId}/step/verify/resume?project_id=${encodeURIComponent(projectId)}`)}, {method:'POST',headers:{'content-type':'application/json'},body:${JSON.stringify(JSON.stringify({content}))}}).then(r=>r.status)`)
    assert.equal(accepted,200)
    for(const target of [sessionId,attached.sessionId]) {
      await waitText(original,target)
      let completed=false
      for(let i=0;i<240;i++) {
        completed=await evaluate(`[...document.querySelectorAll('.chat-message-row[data-message-role="assistant"]')].some(el=>el.innerText.includes(${JSON.stringify(expected)}))`,target)
        if(completed) break
        await new Promise(resolve=>setTimeout(resolve,250))
      }
      assert.ok(completed,'Actual assistant bubble did not contain the real model receipt')
      const count=await evaluate(`[...document.querySelectorAll('.chat-message-row[data-message-role="user"]')].filter(el=>el.innerText.includes(${JSON.stringify(content)})).length`,target)
      assert.equal(count,1,'Actual browser lost or duplicated the live user original')
    }
    browserEvidence={historyFault:fault, reloadOriginalPreserved:true, simultaneousProductTabs:2, userBubblesPerTab:1, realModelReceipt:expected}
  }
  let directEvidence
  if (options.direct) {
    const { result } = await call('Runtime.evaluate', { expression: `(() => {
      const handle=window.__workstepDirect?.handle;
      return {open:handle?.transport.isOpen,mode:handle?.transportMode};
    })()`, returnByValue: true }, sessionId)
    directEvidence = result.value
    assert.equal(directEvidence.open, true, 'Actual data channel was not established')
    assert.equal(directEvidence.mode, 'webrtc', 'Connection fell back to a non-WebRTC path')
    const { projectId, content, expected } = options.direct
    const api = `/api/task/${options.taskId}/step/verify/resume?project_id=${encodeURIComponent(projectId)}`
    const accepted = await call('Runtime.evaluate', { expression:
      `window.__workstepDirect.handle.transport.fetch(${JSON.stringify(api)},{method:'POST',headers:{'content-type':'application/json'},body:${JSON.stringify(JSON.stringify({content}))}}).then(async response=>({status:response.status,body:await response.json()}))`,
      awaitPromise: true, returnByValue: true }, sessionId)
    assert.equal(accepted.result.value.status, 200, 'Real resume through WebRTC failed')
    let completed = false
    for (let retry = 0; retry < 120; retry++) {
      const history = await call('Runtime.evaluate', { expression:
        `window.__workstepDirect.handle.transport.fetch(${JSON.stringify(`/api/task/${options.taskId}/history?project_id=${encodeURIComponent(projectId)}&limit=100`)}).then(response=>response.json())`, awaitPromise: true, returnByValue: true }, sessionId)
      const rows = history.result.value.messages || []
      const answer = rows.filter(row=>row.role==='assistant'&&row.channel==='execution').at(-1)
      if (answer?.run_status === 'succeeded' && answer.content.trim() === expected) { completed = true; break }
      await new Promise(resolve => setTimeout(resolve, 250))
    }
    assert.ok(completed, 'Real model did not return the WebRTC continuation marker')
    directEvidence.modelReceipt = expected
  }
  const screenshots = []
  for (const width of options.widths || [1440, 390]) {
    await call('Emulation.setDeviceMetricsOverride', { width, height: 1000, deviceScaleFactor: 1, mobile: width < 1024 }, sessionId)
    await new Promise(resolve => setTimeout(resolve, 300))
    const { data } = await call('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false }, sessionId)
    const name = `${options.name}-${width}.png`
    await fs.writeFile(path.join(output, name), Buffer.from(data, 'base64'))
    screenshots.push(name)
  }
  await fs.writeFile(path.join(output, `${options.name}-visible.txt`), body)
  console.log(JSON.stringify({ screenshots, directEvidence, browserEvidence }))
} finally {
  clearTimeout(deadline)
  await call('Browser.close').catch(() => browser.kill())
  browser.kill()
}
