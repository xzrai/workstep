// Render the production file preview offline; no application server is required.
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import path from 'node:path'
import { build } from 'vite'

const task = path.resolve('../../tmp/artifact-toolbar')
const out = path.join(task, 'browser')
const src = path.resolve('src')
await fs.mkdir(task, { recursive: true })
await fs.writeFile(path.join(task, 'fixture.tsx'), `
import React from ${JSON.stringify(path.resolve('node_modules/react/index.js'))}
import {createRoot} from ${JSON.stringify(path.resolve('node_modules/react-dom/client.js'))}
import {I18nProvider,useLocaleStore} from ${JSON.stringify(src + '/i18n/index.tsx')}
import {deDE} from ${JSON.stringify(src + '/i18n/locales/de-DE.ts')}
import {fsApi} from ${JSON.stringify(src + '/api/client.ts')}
import FilePreviewDialog from ${JSON.stringify(src + '/components/FilePreviewDialog.tsx')}
import ${JSON.stringify(src + '/index.css')}
import ${JSON.stringify(src + '/mobile.css')}
await useLocaleStore.persist.rehydrate()
const locale=new URLSearchParams(location.search).get('locale') || 'zh-CN'
// These entries currently fall back to Chinese; supply long fixture translations.
if(locale==='de-DE') {
  deDE.artifact.htmlFile='HTML-Datei'
  deDE.artifact.openWindow='In neuem Fenster öffnen'
  deDE.prototype.title='Prototyp bearbeiten'
}
useLocaleStore.setState({locale,language:null})
fsApi.preview=async()=>({type:'text',content:'<h1>Preview fixture</h1>',content_type:'text/html',extension:'.html',file_size:24})
createRoot(document.getElementById('root')).render(<I18nProvider><FilePreviewDialog path="/fixture/long-directory-name/index.html" name="index.html" projectId="fixture" onClose={()=>{}}/></I18nProvider>)
`)
await build({ configFile: false, logLevel: 'error', define: { 'process.env.NODE_ENV': JSON.stringify('production') },
  resolve: { alias: { react: path.resolve('node_modules/react'), 'react-dom': path.resolve('node_modules/react-dom') } },
  build: { outDir: out, emptyOutDir: false, minify: false,
    target: 'esnext', lib: { entry: path.join(task, 'fixture.tsx'), formats: ['es'], fileName: () => 'fixture.js' }, cssCodeSplit: false } })
const { chromium } = await import('../../desktop/node_modules/playwright-core/index.mjs')
const browser = await chromium.launch({ executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true })
try {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 }, hasTouch: true, reducedMotion: 'reduce' })
  await page.route('**/*', async route => {
    const url = new URL(route.request().url())
    if (url.pathname.endsWith('.js')) return route.fulfill({ contentType: 'text/javascript', body: await fs.readFile(path.join(out, path.basename(url.pathname)), 'utf8') })
    if (url.pathname === '/fixture.css') return route.fulfill({ contentType: 'text/css', body: await fs.readFile(out + '/web.css', 'utf8') })
    return route.fulfill({ contentType: 'text/html; charset=utf-8', body: '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><link rel="stylesheet" href="/fixture.css"><div id="root"></div><script type="module" src="/fixture.js"></script>' })
  })
  for (const locale of ['zh-CN', 'de-DE']) for (const scale of [1, 1.3]) for (const width of [320, 390, 1023, 1024, 1440]) {
    await page.setViewportSize({ width, height: 844 })
    await page.goto('http://localhost/fixture?locale=' + locale + '&width=' + width + '&scale=' + scale)
    await page.locator('.artifact-html-frame').waitFor()
    assert.equal(await page.locator('html').getAttribute('lang'), locale)
    await page.evaluate(scale => document.documentElement.style.setProperty('--font-scale', String(scale)), scale)
    const buttons = page.locator('.artifact-html-preview button, .artifact-html-preview a.btn')
    assert.equal(await buttons.count(), 4)
    const geometry = await buttons.evaluateAll(elements => elements.map(el => {
      const rect = el.getBoundingClientRect()
      const range = document.createRange()
      range.selectNodeContents(el)
      const content = range.getBoundingClientRect()
      return { x: rect.x, y: rect.y, right: rect.right, bottom: rect.bottom, width: rect.width,
        height: rect.height, contentLeft: content.left, contentRight: content.right,
        icons: [...el.querySelectorAll('svg')].map(svg => ({ width: svg.getBoundingClientRect().width, expected: Number(svg.getAttribute('width')) })) }
    }))
    const context = `${locale}, scale=${scale}, width=${width}`
    const bounds = await page.locator('.artifact-file-header').evaluate(el => ({left:el.getBoundingClientRect().left,right:el.getBoundingClientRect().left+el.scrollWidth}))
    const centers = await page.locator('.artifact-file-label, .artifact-file-actions > .btn').evaluateAll(elements => elements.map(el => {
      const rect = el.getBoundingClientRect()
      return rect.y + rect.height / 2
    }))
    assert.ok(Math.max(...centers) - Math.min(...centers) < 1, `file label and all actions stay on one row: ${context}`)
    for (const [index, rect] of geometry.entries()) {
      assert.ok(rect.x >= bounds.left && rect.right <= bounds.right + 1, `toolbar action within its scroll area: ${context}`)
      assert.ok(rect.contentLeft >= rect.x - 1 && rect.contentRight <= rect.right + 1, `action content fits its hit area: ${context}`)
      for (const icon of rect.icons) assert.equal(icon.width, icon.expected, `icon remains full size: ${context}`)
      for (const other of geometry.slice(index + 1)) {
        assert.ok(rect.right <= other.x || other.right <= rect.x || rect.bottom <= other.y || other.bottom <= rect.y, `actions do not overlap: ${context}`)
      }
    }
    assert.ok(Math.max(...geometry.map(rect => rect.height)) - Math.min(...geometry.map(rect => rect.height)) < 1, `actions share one height: ${context}`)
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, `no page overflow: ${context}`)
    await buttons.last().scrollIntoViewIfNeeded()
    const last = await buttons.last().boundingBox()
    assert.ok(last.x >= 0 && last.x + last.width <= width, `last action can be reached: ${context}`)
    await page.locator('.artifact-file-header').evaluate(el => { el.scrollLeft = 0 })
    if (scale === 1 && locale === 'zh-CN') await page.screenshot({ path: path.join(task, `${width}.png`) })
    if (scale === 1.3 && locale === 'de-DE' && width === 320) await page.screenshot({ path: path.join(task, '320-de-enlarged.png') })
  }
  console.log('Artifact toolbar passed: 320/390/1023/1024/1440px, Chinese/German, normal/enlarged text, icon sizes and non-overlapping hit areas.')
} finally {
  await browser.close()
}
