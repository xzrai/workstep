// Verify the mobile "添加项目 → 新建文件夹" layout keeps the directory file list
// visible when the soft keyboard shrinks the viewport (Android adjustResize).
// Renders the real ProjectConnectionDialog with isolated synthetic directory data,
// opens the create-folder input, simulates the IME by shrinking the viewport, and
// asserts the file list no longer collapses. Artifacts land in tmp/mobile-project-connection/.
import fs from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { spawn } from 'node:child_process'
import assert from 'node:assert/strict'
import { pathToFileURL } from 'node:url'

const root = fileURLToPath(new URL('../', import.meta.url))
const artifacts = path.resolve(root, '../../tmp/mobile-project-connection')
await fs.mkdir(artifacts, { recursive: true })

const { build } = await import(pathToFileURL(path.join(root, 'node_modules/esbuild/lib/main.js')).href)
const bundle = await build({
  stdin: {
    resolveDir: root,
    loader: 'tsx',
    contents: `
      import React from 'react'
      import { createRoot } from 'react-dom/client'
      import ProjectConnectionDialog from './src/components/ProjectConnectionDialog'
      import { I18nProvider, useLocaleStore } from './src/i18n'
      import { fsApi } from './src/api/client'
      import { useProjectStore } from './src/stores/projectStore'
      import { useUserSettingsStore } from './src/stores/userSettingsStore'
      import { useManagedModeStore } from './src/stores/managedModeStore'

      useLocaleStore.setState({ locale: 'zh-CN' })
      useManagedModeStore.setState({ managed: false, loading: false })
      useUserSettingsStore.setState({ loaded: true, defaultProjectDirectory: '/Users/example/Desktop', load: async () => {} })
      useProjectStore.setState({ initProject: async () => ({ id: 'x', name: 'x', path: '/x', workflows: [], steps: [] }) })
      fsApi.browse = async (p) => ({ path: p || '/Users/example/Desktop', parent: '/Users', entries: Array.from({ length: 24 }, (_, i) => ({
        name: 'folder-' + i, path: (p || '/Users/example/Desktop') + '/folder-' + i, type: 'directory',
      })) })

      function App() {
        const [open, setOpen] = React.useState(true)
        return <I18nProvider><ProjectConnectionDialog open={open} onClose={() => setOpen(false)} onConnected={() => {}} /></I18nProvider>
      }
      createRoot(document.getElementById('root')).render(<App />)
    `,
  },
  bundle: true, write: false, format: 'iife', platform: 'browser', jsx: 'automatic',
  loader: { '.css': 'empty' },
  define: { 'process.env.NODE_ENV': '"production"' },
})

const cssFiles = ['index.css', 'mobile.css',
  'components/ProjectConnectionDialog.css', 'components/DirectoryBrowser.css']
const css = (await Promise.all(cssFiles.map(f => fs.readFile(path.join(root, 'src', f), 'utf8')))).join('\n')
const preview = path.join(artifacts, 'preview.html')
await fs.writeFile(preview, `<!doctype html><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover, interactive-widget=resizes-content"><style>${css}\nhtml,body{margin:0;height:100%}</style><div id="root"></div><script>${bundle.outputFiles[0].text}</script>`)

const browser = spawn(process.env.CHROME_BINARY || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  ['--headless=new', '--disable-gpu', '--no-first-run', `--user-data-dir=${path.join(artifacts, 'chrome')}`, '--remote-debugging-pipe'],
  { stdio: ['ignore', 'ignore', 'ignore', 'pipe', 'pipe'] })

let sequence = 0
let buffer = ''
const pending = new Map()
const exceptions = []
browser.stdio[4].on('data', data => {
  buffer += data
  let end
  while ((end = buffer.indexOf('\0')) >= 0) {
    const message = JSON.parse(buffer.slice(0, end))
    buffer = buffer.slice(end + 1)
    if (message.id) { pending.get(message.id)?.(message); pending.delete(message.id) }
    else if (message.method === 'Runtime.exceptionThrown') exceptions.push(message.params.exceptionDetails?.exception?.description || message.params.exceptionDetails?.text)
  }
})
const call = (method, params = {}, sessionId) => new Promise(resolve => {
  const id = ++sequence
  pending.set(id, resolve)
  browser.stdio[3].write(JSON.stringify({ id, method, params, sessionId }) + '\0')
})
const evaluate = async (expression, sessionId) => {
  const { result } = await call('Runtime.evaluate', { returnByValue: true, expression }, sessionId)
  if (result?.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text)
  return result?.result?.value
}
const setMetrics = (sessionId, width, height) => call('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: width <= 1023 }, sessionId)
const measure = (sessionId) => evaluate(`(() => {
  const box = sel => { const el = document.querySelector(sel); if (!el) return null; const b = el.getBoundingClientRect();
    return { top: Math.round(b.top), bottom: Math.round(b.bottom), height: Math.round(b.height) }; };
  const body = document.querySelector('.project-connection-body');
  return JSON.stringify({
    vh: window.innerHeight,
    bodyOverflowY: body ? getComputedStyle(body).overflowY : null,
    bodyScrollable: body ? body.scrollHeight > body.clientHeight + 1 : false,
    panel: box('.directory-browser-panel'),
    create: box('.directory-browser-create'),
    list: box('.directory-browser-list'),
    rows: document.querySelectorAll('.directory-browser-option').length,
  });
})()`, sessionId)

const timeout = setTimeout(() => browser.kill(), 90000)
const results = []
try {
  const { result: { targetId } } = await call('Target.createTarget', { url: 'about:blank' })
  const { result: { sessionId } } = await call('Target.attachToTarget', { targetId, flatten: true })
  await call('Page.enable', {}, sessionId)
  await call('Runtime.enable', {}, sessionId)
  await call('Emulation.setTouchEmulationEnabled', { enabled: true }, sessionId)

  // [width, height, label, expectMobileKeyboardFix]
  const cases = [[320, 568, 'small', true], [390, 844, 'phone', true], [1023, 768, 'large', true], [1440, 900, 'desktop', false]]
  for (const [width, height, label, mobile] of cases) {
    await setMetrics(sessionId, width, height)
    await call('Page.navigate', { url: `file://${preview}` }, sessionId)
    await new Promise(r => setTimeout(r, 350))
    assert.equal(await evaluate(`Boolean(document.querySelector('.project-connection-dialog'))`, sessionId), true, `${label}: dialog rendered`)

    await evaluate(`[...document.querySelectorAll('button')].find(b => b.textContent?.includes('新建文件夹'))?.click()`, sessionId)
    await new Promise(r => setTimeout(r, 150))

    const closed = JSON.parse(await measure(sessionId))
    assert.ok(closed.list && closed.list.height > 0, `${label}: list visible with keyboard closed`)
    assert.ok(closed.create && closed.create.height > 0, `${label}: create input visible`)
    await fs.writeFile(path.join(artifacts, `${label}-closed.png`), Buffer.from((await call('Page.captureScreenshot', { format: 'png' }, sessionId)).result.data, 'base64'))

    if (mobile) {
      // Simulate the Android IME opening: adjustResize shrinks the WebView viewport.
      const shrunk = Math.max(360, height - Math.round(height * 0.42))
      await setMetrics(sessionId, width, shrunk)
      await new Promise(r => setTimeout(r, 200))
      const open = JSON.parse(await measure(sessionId))
      assert.ok(open.list && open.list.height > 0, `${label}: file list must not collapse when keyboard opens (got ${open.list?.height})`)
      assert.ok(open.create && open.create.height > 0, `${label}: create input stays visible when keyboard opens`)
      assert.equal(open.bodyOverflowY, 'auto', `${label}: body scrolls so the list and lower fields stay reachable`)
      assert.ok(open.rows > 0, `${label}: directory rows present`)
      await fs.writeFile(path.join(artifacts, `${label}-keyboard-open.png`), Buffer.from((await call('Page.captureScreenshot', { format: 'png' }, sessionId)).result.data, 'base64'))
      results.push({ label, width, keyboardHeight: shrunk, listHeight: open.list.height, bodyScrollable: open.bodyScrollable, rows: open.rows })
      await setMetrics(sessionId, width, height)
    } else {
      // Desktop keeps the centered fixed-height dialog with a non-scrolling body.
      assert.equal(closed.bodyOverflowY, 'hidden', `${label}: desktop body does not scroll`)
      results.push({ label, width, listHeight: closed.list.height, bodyScrollable: closed.bodyScrollable, rows: closed.rows })
    }
  }
  assert.deepEqual(exceptions, [], 'no runtime exceptions')
} finally {
  clearTimeout(timeout)
  await call('Browser.close')
  browser.kill()
}
await fs.writeFile(path.join(artifacts, 'results.json'), JSON.stringify(results, null, 2))
console.log(JSON.stringify(results, null, 2))