/** Capture production ChatWorkspace rendering data from the isolated live daemon. */
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createInterface } from 'node:readline'
import { chromium } from '../../desktop/node_modules/playwright-core/index.mjs'

const [server, output, project] = process.argv.slice(2)
const base = new URL(server)
assert.equal(base.hostname, '127.0.0.1')
const dist = fileURLToPath(new URL('../dist/', import.meta.url))
await fs.access(path.join(dist, 'index.html'))
const executable = process.env.WORKSTEP_TEST_CHROMIUM || (process.platform === 'darwin'
  ? '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' : undefined)
const browser = await chromium.launch({ executablePath: executable })
const pages = []
try {
  const addPage = async width => {
    const mobile = width <= 1023
    const page = await browser.newPage({
      viewport: { width, height: 900 }, locale: 'zh-CN',
      hasTouch: mobile, isMobile: mobile,
      extraHTTPHeaders: { 'x-workstep-desktop-token': process.env.WORKSTEP_DESKTOP_TOKEN },
    })
    const quickStart = page.locator('dialog.quick-start-shell[open]')
    await page.addLocatorHandler(quickStart, async () => {
      await quickStart.getByRole('button', { name: '关闭', exact: true }).click()
    })
    await page.route('**/*', async route => {
      const url = new URL(route.request().url())
      if (url.origin !== base.origin) return route.abort()
      if (url.pathname.startsWith('/api/') || url.pathname === '/ws') return route.continue()
      const file = path.resolve(dist, url.pathname === '/chat' || url.pathname === '/' ? 'index.html' : '.' + url.pathname)
      if (!file.startsWith(dist)) return route.abort()
      try { await fs.access(file); return route.fulfill({ path: file }) }
      catch { return route.fulfill({ status: 404 }) }
    })
    pages.push([width, page])
  }
  for (const width of [390, 1440]) await addPage(width)
  await fs.mkdir(path.join(output, 'screenshots'), { recursive: true })
  const sessionUrl = session => {
    const url = new URL('/chat', base)
    url.searchParams.set('project', project)
    url.searchParams.set('session', session)
    return url.href
  }
  const open = async (page, session) => {
    const pending = page.waitForResponse(response => response.ok() &&
      new URL(response.url()).pathname.endsWith(`/chat-sessions/${session}/roundtable`))
    await page.goto(sessionUrl(session), { waitUntil: 'domcontentloaded' })
    await pending
    const workspace = page.locator('.roundtable-chat')
    await workspace.waitFor()
    const firstUse = page.locator('#first-use-name')
    if (await firstUse.isVisible()) {
      await firstUse.fill('圆桌验收')
      await page.getByRole('button', { name: '直接进入' }).click()
      await firstUse.waitFor({ state: 'hidden' })
    }
    return workspace
  }
  const selectRecipient = (workspace, name) => workspace.locator('.roundtable-recipients')
    .getByRole('button', { name, exact: true }).click()
  const composerStop = workspace => workspace.locator('.chat-input-send[data-state="stopped"]')
  for await (const line of createInterface({ input: process.stdin, crlfDelay: Infinity })) {
    try {
      const { session, name, view, visible, send, resume, row, stop, recipient, canStop, boardTask, noError, discussion } = JSON.parse(line)
      if (stop) {
        const page = pages[0][1]
        const workspace = await open(page, session)
        assert.equal(await composerStop(workspace).count(), 0)
        await selectRecipient(workspace, stop.recipient)
        const responsePromise = page.waitForResponse(response => response.request().method() === 'POST' &&
          new URL(response.url()).pathname.endsWith(`/${session}/roundtable/stop`))
        await composerStop(workspace).click()
        const response = await responsePromise
        assert.equal(response.request().postDataJSON().message_id, stop.messageId)
        assert.equal(response.ok(), true, `Roundtable stop returned ${response.status()}`)
        console.log(JSON.stringify({ ok: true, delivery: { response: await response.json() } }))
        continue
      }
      if (resume) {
        const page = pages[0][1]
        const workspace = await open(page, session)
        const pending = page.waitForResponse(response => response.request().method() === 'POST' &&
          new URL(response.url()).pathname.endsWith(`/${session}/roundtable/resume`))
        await workspace.getByRole('button', { name: '继续', exact: true }).click()
        const response = await pending
        assert.equal(response.request().postDataJSON().from_round_id, resume.roundId)
        assert.equal(response.ok(), true, `Roundtable resume returned ${response.status()}`)
        console.log(JSON.stringify({ ok: true, delivery: { response: await response.json() } }))
        continue
      }
      if (send) {
        const page = pages[1][1]
        const workspace = page.url() === sessionUrl(session) ? page.locator('.roundtable-chat') : await open(page, session)
        if (send.recipient) await selectRecipient(workspace, send.recipient)
        await workspace.locator('.chat-input-frame textarea:visible').fill(send.content)
        const [response] = await Promise.all([
          page.waitForResponse(response => response.request().method() === 'POST'
            && new URL(response.url()).pathname.endsWith(`/${session}/roundtable/messages/text`)),
          workspace.locator('.chat-input-send[data-state="active"]').click(),
        ]).catch(async error => {
          await page.screenshot({ path: path.join(output, 'screenshots', 'send-failed.png') })
          throw error
        })
        const request = response.request()
        assert.match(request.headers()['content-type'], /^text\/plain/)
        assert.equal(new URL(request.url()).searchParams.get('target_agent_id'), send.recipientId ?? null)
        assert.equal(request.postData(), send.content)
        assert.equal(response.ok(), true, `Roundtable message returned ${response.status()}`)
        console.log(JSON.stringify({ ok: true, delivery: { response: await response.json(), key: request.headers()['idempotency-key'] } }))
        continue
      }
      assert.match(name, /^[a-zA-Z0-9_-]+$/)
      if ((row || recipient || boardTask || discussion) && pages.length === 2) {
        for (const width of [320, 1023, 1024]) await addPage(width)
      }
      for (const [width, page] of pages) {
        if (!row && !recipient && !boardTask && !discussion && width !== 390 && width !== 1440) continue
        const workspace = await open(page, session)
        if (recipient) await selectRecipient(workspace, recipient)
        if (canStop != null) assert.equal(await composerStop(workspace).count(), Number(canStop))
        if (noError) assert.equal(await workspace.locator('.assistant-chat-error').count(), 0)
        if (recipient) assert.doesNotMatch(await workspace.locator('.roundtable-member-list').innerText(), /排队/)
        if (view === 'board') await workspace.getByRole('tab', { name: '看板' }).click()
        if (boardTask) {
          const board = workspace.locator('.roundtable-board-panel .roundtable-board')
          await board.waitFor()
          assert.equal(await board.locator('.roundtable-board-assignments').count(), 0)
        }
        if (name === '01-empty') await workspace.locator('.roundtable-welcome').waitFor()
        if (visible) await workspace.locator('.chat-bubble--assistant').filter({ hasText: visible }).last().waitFor()
        if (row) {
          assert.match(row.id, /^[a-zA-Z0-9_-]+$/)
          const message = workspace.locator(`[data-roundtable-message][data-message-id="${row.id}"]`)
          await message.waitFor()
          if (row.mentions) {
            const mentions = await message.locator('.roundtable-message-mention').allTextContents()
            assert.deepEqual(mentions.sort(), [...row.mentions].sort())
          }
          if (row.referenceCount !== undefined) assert.equal(await message.locator('.roundtable-reference-link').count(), row.referenceCount)
          await message.scrollIntoViewIfNeeded()
        }
        if (discussion) {
          assert.ok(discussion.every(step => /^[a-zA-Z0-9_-]+$/.test(step.id)))
          const rows = workspace.locator('[data-roundtable-message][data-message-id]')
          const expected = discussion.map(step => step.id)
          const rendered = await rows.evaluateAll(items => items.map(item => item.getAttribute('data-message-id')))
          assert.deepEqual(rendered.slice(rendered.indexOf(expected[0])), expected)
          for (const [index, step] of discussion.entries()) {
            if (!index) continue
            const message = rows.and(workspace.locator(`[data-message-id="${step.id}"]`))
            assert.deepEqual(await message.locator('.roundtable-message-mention').allTextContents(),
              step.mentions.map(mention => `@${mention}`))
            const link = message.locator('button.roundtable-reference-link').filter({ hasText: step.from })
            assert.ok(await link.count() > 0, `Missing quote back to ${step.from}`)
            await link.first().click()
            await page.waitForFunction(id => document.activeElement?.getAttribute('data-message-id') === id, expected[index - 1])
            if (width === 390 || width === 1440) {
              await message.scrollIntoViewIfNeeded()
              await page.screenshot({ path: path.join(output, 'screenshots', `${name}-step-${index}-${width}.png`), animations: 'disabled' })
            }
          }
          await rows.and(workspace.locator(`[data-message-id="${expected.at(-1)}"]`)).scrollIntoViewIfNeeded()
        }
        await page.evaluate(() => document.fonts.ready)
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false)
        await page.screenshot({ path: path.join(output, 'screenshots', `${name}-${width}.png`), animations: 'disabled' })
      }
      console.log(JSON.stringify({ ok: true }))
    } catch (error) {
      console.log(JSON.stringify({ ok: false, error: error instanceof Error ? error.message.slice(0, 1500) : String(error) }))
    }
  }
} finally {
  await browser.close()
}
