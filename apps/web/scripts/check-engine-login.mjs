import fs from 'node:fs/promises'
import path from 'node:path'
import assert from 'node:assert/strict'
import { build } from 'vite'
import { chromium } from '../../desktop/node_modules/playwright-core/index.mjs'

const root = path.resolve(import.meta.dirname, '..')
const output = path.resolve(root, '../../tmp/engine-login/browser')
await fs.mkdir(output, { recursive:true })
await build({ root, logLevel:'error', publicDir:false, build:{outDir:output,emptyOutDir:true,
  rolldownOptions:{input:path.join(root,'tests/fixtures/engine-login/index.html')} } })
const browser = await chromium.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless:true})
const results = []
try {
  for (const width of [320,390,1023,1024,1440]) {
    const page = await browser.newPage({viewport:{width,height:900}})
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    await page.route('https://login.invalid/**', async route => {
      const pathname = new URL(route.request().url()).pathname
      if (pathname.startsWith('/api/')) return route.fulfill({json:{}})
      const file = pathname === '/' ? path.join(output,'tests/fixtures/engine-login/index.html') : path.join(output, pathname)
      try { return route.fulfill({body:await fs.readFile(file),contentType:pathname.endsWith('.js')?'text/javascript':pathname.endsWith('.css')?'text/css':'text/html'}) }
      catch { return route.fulfill({status:404}) }
    })
    await page.goto('https://login.invalid/')
    await page.locator('.engine-settings-expand-button').click()
    const control = page.locator('.engine-login-control')
    await control.getByRole('button',{name:'登录',exact:true}).waitFor()
    const select = page.locator('.engine-login-provider .skin-select-trigger')
    const loginButton = control.getByRole('button',{name:'登录',exact:true})
    const a = await select.boundingBox(), b = await loginButton.boundingBox()
    assert.ok(Math.abs(a.y-b.y)<1 && Math.abs(a.height-b.height)<1 && b.x>=a.x+a.width && b.x-a.x-a.width<=12)
    assert.equal(await control.locator('.engine-login-title,.engine-login-status').count(),0)
    await page.screenshot({path:path.join(output,`idle-${width}.png`)})
    await control.getByRole('button',{name:'登录',exact:true}).click()
    const link = control.getByRole('link',{name:'打开浏览器授权'})
    await link.waitFor()
    assert.equal(await link.getAttribute('target'), '_blank')
    await control.getByLabel('授权码',{exact:true}).fill('browser-fixture-code')
    const geometry = await control.evaluate(element => {
      const bounds = element.getBoundingClientRect()
      return {left:bounds.left,right:bounds.right,overflow:element.scrollWidth>element.clientWidth,
        controls:[...element.querySelectorAll('input,button,a')].map(item=>({tag:item.tagName,width:item.getBoundingClientRect().width,height:item.getBoundingClientRect().height}))}
    })
    assert.ok(geometry.left>=0 && geometry.right<=width && !geometry.overflow, JSON.stringify(geometry))
    await page.screenshot({path:path.join(output,`waiting-${width}.png`)})
    assert.ok(geometry.controls.every(item=>item.width>0&&item.height>=(width<=1023?32:24)),JSON.stringify(geometry))
    await control.getByRole('button',{name:'完成登录',exact:true}).click()
    await control.getByText('正在验证授权…',{exact:true}).waitFor()
    assert.equal(await control.locator('input').count(),0)
    await page.screenshot({path:path.join(output,`submitting-${width}.png`)})
    await page.evaluate(()=>window.engineLoginFixture.succeed())
    await control.getByRole('button',{name:'重新登录',exact:true}).waitFor()
    assert.deepEqual(await page.evaluate(()=>window.engineLoginFixture.submissions()),['browser-fixture-code'])
    await control.getByRole('button',{name:'重新登录',exact:true}).click()
    await control.getByRole('button',{name:'取消登录',exact:true}).click()
    await control.getByRole('button',{name:'登录',exact:true}).waitFor()
    await control.getByRole('button',{name:'登录',exact:true}).click()
    await page.evaluate(()=>window.engineLoginFixture.fail())
    await control.getByText('登录已超时，请重新登录。',{exact:true}).waitFor()
    await page.screenshot({path:path.join(output,`timeout-${width}.png`)})
    assert.deepEqual(errors,[])
    results.push({width,geometry,codeSubmission:true,completion:true,cancel:true,timeout:true})
    await page.close()
    for (const engine of ['codex', 'codex_sdk']) {
      const device = await browser.newPage({viewport:{width,height:900}})
      await device.route('https://login.invalid/**', async route => {
        const pathname = new URL(route.request().url()).pathname
        if (pathname.startsWith('/api/')) return route.fulfill({json:{}})
        const file = pathname === '/' ? path.join(output,'tests/fixtures/engine-login/index.html') : path.join(output,pathname)
        return route.fulfill({body:await fs.readFile(file),contentType:pathname.endsWith('.js')?'text/javascript':pathname.endsWith('.css')?'text/css':'text/html'})
      })
      await device.goto(`https://login.invalid/?engine=${engine}`)
      await device.locator('.engine-settings-expand-button').click()
      const login = device.locator('.engine-login-control')
      await login.getByRole('button',{name:'登录',exact:true}).click()
      await login.getByText('ABCD-1234',{exact:true}).waitFor()
      assert.equal(await login.locator('input').count(),0)
      assert.equal(await login.locator('a').getAttribute('href'),'https://auth.openai.com/codex/device')
      for (const scale of [1,1.3]) {
        await device.evaluate(value => document.documentElement.style.setProperty('--font-scale',String(value)), scale)
        assert.ok(await login.evaluate(el=>el.scrollWidth<=el.clientWidth))
        assert.ok(await device.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))
        await device.screenshot({path:path.join(output,`${engine}-${width}-${scale}.png`)})
      }
      await device.locator(`#engine-config-${engine}-provider_id`).selectOption('supplier')
      assert.equal(await login.count(),0)
      const modelSelect = device.locator(`#default-model-${engine}`)
      await modelSelect.locator('option[value="supplier-model-1"]').waitFor({state:'attached'})
      const refreshModels = device.locator('.engine-settings-small-action').filter({hasText:'刷新'})
      await refreshModels.click()
      await modelSelect.locator('option[value="supplier-model-2"]').waitFor({state:'attached'})
      assert.equal(await modelSelect.locator('option[value="supplier-model-1"]').count(),0)
      const modelRow = refreshModels.locator('..')
      assert.ok(await modelRow.evaluate(el=>el.scrollWidth<=el.clientWidth))
      await device.screenshot({path:path.join(output,`${engine}-supplier-models-${width}.png`)})
      await device.locator(`#engine-config-${engine}-provider_id`).selectOption('')
      await login.getByText('ABCD-1234',{exact:true}).waitFor()
      await device.evaluate(()=>window.engineLoginFixture.succeed())
      await login.getByRole('button',{name:'重新登录',exact:true}).waitFor()
      await device.goto(`https://login.invalid/?engine=${engine}&authenticated=1`)
      await device.locator('.engine-settings-expand-button').click()
      await login.getByRole('button',{name:'重新登录',exact:true}).waitFor()
      await device.screenshot({path:path.join(output,`${engine}-existing-auth-${width}.png`)})
      await login.getByRole('button',{name:'重新登录',exact:true}).click()
      await login.getByText('ABCD-1234',{exact:true}).waitFor()
      await login.getByRole('button',{name:'取消登录',exact:true}).click()
      await device.goto(`https://login.invalid/?engine=${engine}&authenticated=1&completed=1&saved_supplier=1`)
      await device.locator('.engine-settings-expand-button').click()
      const supplier = device.locator(`#engine-config-${engine}-provider_id`)
      await supplier.selectOption('')
      await login.getByRole('button',{name:'重新登录',exact:true}).waitFor()
      assert.equal(await supplier.inputValue(), '')
      await supplier.selectOption('supplier')
      await supplier.selectOption('')
      await login.getByRole('button',{name:'重新登录',exact:true}).waitFor()
      assert.equal(await supplier.inputValue(), '')
      await device.screenshot({path:path.join(output,`${engine}-native-after-login-${width}.png`)})
      results.push({width,engine,deviceCode:true,providerVisibility:true,completion:true})
      await device.close()
    }
    // CodeBuddy exposes two independent entries: CLI account and WorkBuddy credits.
    for (const width of [320, 390, 1023, 1440]) {
      const cb = await browser.newPage({viewport:{width,height:900}})
      await cb.route('https://login.invalid/**', async route => {
        const pathname = new URL(route.request().url()).pathname
        if (pathname.startsWith('/api/')) return route.fulfill({json:{}})
        const file = pathname === '/' ? path.join(output,'tests/fixtures/engine-login/index.html') : path.join(output,pathname)
        try { return route.fulfill({body:await fs.readFile(file),contentType:pathname.endsWith('.js')?'text/javascript':pathname.endsWith('.css')?'text/css':'text/html'}) }
        catch { return route.fulfill({status:404}) }
      })
      await cb.goto('https://login.invalid/?engine=codebuddy&methods=1')
      await cb.locator('.engine-settings-expand-button').click()
      const controls = cb.locator('.engine-login-control')
      assert.equal(await controls.count(),2,'codebuddy must render native and credits entries')
      const native = controls.first()
      const credits = controls.last()
      await native.getByRole('button',{name:'登录',exact:true}).waitFor()
      const method = native.locator('select').first()
      await method.waitFor()
      assert.deepEqual(await method.locator('option').allTextContents(),['Google / GitHub','微信','Login with iOA'])
      await native.getByRole('button',{name:'登录',exact:true}).click()
      assert.equal(await native.locator('a').getAttribute('href'),'https://accounts.google.com/o/oauth2/auth?state=fixture')
      await cb.evaluate(()=>window.engineLoginFixture.succeed())
      await native.getByRole('button',{name:'重新登录',exact:true}).waitFor()
      await credits.getByRole('button',{name:'登录积分账号',exact:true}).waitFor()
      assert.ok(await cb.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),`codebuddy overflow at ${width}`)
      await cb.screenshot({path:path.join(output,`codebuddy-two-entries-${width}.png`)})
      await cb.goto('https://login.invalid/?engine=codebuddy&methods=1&authenticated=1')
      await cb.locator('.engine-settings-expand-button').click()
      await cb.locator('.engine-login-control').first().locator('.engine-login-account').getByText('tester').waitFor()
      results.push({width,engine:'codebuddy',twoEntries:true,methodSelect:true,accountName:true})
      await cb.close()
    }
    for (const engine of ['claude', 'claude_agent_sdk']) {
      const native = await browser.newPage({viewport:{width,height:900}})
      await native.route('https://login.invalid/**', async route => {
        const pathname = new URL(route.request().url()).pathname
        if (pathname.startsWith('/api/')) return route.fulfill({json:{}})
        const file = pathname === '/' ? path.join(output,'tests/fixtures/engine-login/index.html') : path.join(output,pathname)
        return route.fulfill({body:await fs.readFile(file),contentType:pathname.endsWith('.js')?'text/javascript':pathname.endsWith('.css')?'text/css':'text/html'})
      })
      await native.goto(`https://login.invalid/?engine=${engine}&authenticated=1`)
      await native.locator('.engine-settings-expand-button').click()
      const control = native.locator('.engine-login-control')
      await control.getByRole('button',{name:'重新登录',exact:true}).click()
      assert.equal(await control.locator('a').getAttribute('href'),'https://claude.ai/oauth/authorize?state=fixture')
      await control.getByLabel('授权码',{exact:true}).fill('test-code#fixture')
      assert.ok(await control.evaluate(el=>el.scrollWidth<=el.clientWidth))
      await native.screenshot({path:path.join(output,`${engine}-waiting-${width}.png`)})
      await control.getByRole('button',{name:'完成登录',exact:true}).click()
      await native.evaluate(()=>window.engineLoginFixture.succeed())
      await control.getByRole('button',{name:'重新登录',exact:true}).waitFor()
      assert.equal(await control.locator('input').count(),0)
      results.push({width,engine,codeSubmission:true,completion:true})
      await native.close()
    }
  }
} finally { await browser.close() }
await fs.writeFile(path.join(output,'results.json'),JSON.stringify(results,null,2))
console.log(JSON.stringify(results))
