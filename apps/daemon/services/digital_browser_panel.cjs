// Dedicated child process. Only the daemon can send this process commands.
const { randomUUID } = require('node:crypto')
const { createRequire } = require('node:module')
const { isAbsolute, extname } = require('node:path')
const { createInterface } = require('node:readline')
const { mkdir } = require('node:fs/promises')
const { once } = require('node:events')
const driver = process.argv[2]
const { chromium } = isAbsolute(driver) && !extname(driver)
  ? require(driver)
  : createRequire(driver)('playwright')
const executablePath = process.argv[3]
const profile = process.argv[4]
const viewport = { width: 1024, height: 720 }

async function main() {
  await mkdir(profile, { recursive: true, mode: 0o700 })
  const context = await chromium.launchPersistentContext(profile, {
    viewport, acceptDownloads: false,
    args: ['--renderer-process-limit=4', '--disk-cache-size=67108864'],
    executablePath, headless: true,
    chromiumSandbox: !(process.platform === 'linux' && process.getuid() === 0),
  })
  try {
    const pages = new Map()
    const tasks = new Set()
    const pageVersions = new WeakMap()
    const pageSessions = new WeakMap()
    const [initial, ...extraPages] = context.pages()
    await Promise.all(extraPages.map(page => page.close()))
    if (initial) {
      if (initial.url() !== 'about:blank') await initial.goto('about:blank')
      pages.set('null', preparePage(initial))
    }

    function preparePage(page) {
      page.setDefaultTimeout(5000)
      pageVersions.set(page, randomUUID())
      page.on('framenavigated', frame => {
        if (frame === page.mainFrame()) pageVersions.set(page, randomUUID())
      })
      page.on('popup', popup => void popup.close().catch(() => {}))
      return page
    }

    async function handle(line) {
      const [id, scope, operation, args, resumeUrl] = JSON.parse(line)
      const key = JSON.stringify(scope)
      let page = pages.get(key)
      try {
        if (operation === 'close') {
          if (page) await page.close()
          pages.delete(key)
          await write(id, {})
          return
        }
        if (operation === 'estimate_usage') {
          let bytes = 0
          if (page && !page.isClosed()) {
            const session = await context.newCDPSession(page)
            try {
              const heap = await session.send('Runtime.getHeapUsage')
              bytes = heap.usedSize + (heap.backingStorageSize ?? 0) + (heap.embedderHeapUsedSize ?? 0)
            } finally {
              await session.detach().catch(() => {})
            }
          }
          await write(id, { bytes })
          return
        }
        if (args.frame_version && (!page || page.isClosed() || args.frame_version !== pageVersions.get(page))) {
          await write(id, { opened: Boolean(page && !page.isClosed()),
            error: 'The page changed. Use the refreshed preview and try again.' })
          return
        }
        if (!page || page.isClosed()) {
          page = preparePage(await context.newPage())
          pages.set(key, page)
        }
        if (resumeUrl && page.url() !== resumeUrl) {
          await page.goto(resumeUrl, { waitUntil: 'domcontentloaded', timeout: 8000 })
        }
        const result = {}
        switch (operation) {
          case 'frame': {
            const size = page.viewportSize()
            const width = args.viewport_width || size.width
            const height = args.viewport_height || size.height
            if (width !== size.width || height !== size.height) {
              await page.setViewportSize({ width, height })
              pageVersions.set(page, randomUUID())
            }
            const options = { type: 'jpeg', quality: 65, timeout: 3000, scale: 'css' }
            // Keep history and pixels from the same navigation. A click or
            // submitted form can finish navigating while a frame is captured.
            for (let attempt = 0; attempt < 2; attempt++) {
              const version = pageVersions.get(page)
              try {
                let session = pageSessions.get(page)
                if (!session) {
                  session = await context.newCDPSession(page)
                  pageSessions.set(page, session)
                }
                const bytes = await page.screenshot(options)
                const { currentIndex, entries } = await session.send('Page.getNavigationHistory')
                const title = (await page.title()).trim().slice(0, 512)
                if (version === pageVersions.get(page)) {
                  Object.assign(result, { width, height,
                    url: page.url(), title, frame_version: version, image: bytes.toString('base64'),
                    can_go_back: currentIndex > 0 && entries[currentIndex - 1].url !== 'about:blank',
                    can_go_forward: currentIndex + 1 < entries.length,
                  })
                  break
                }
              } catch (error) {
                if (page.isClosed() || (error.name !== 'TimeoutError' && !error.message.includes('Not attached to an active page'))) throw error
              }
              if (attempt) {
                await write(id, { transient_frame: true })
                return
              }
              await page.waitForLoadState('domcontentloaded', { timeout: 3000 }).catch(error => {
                if (page.isClosed() || (error.name !== 'TimeoutError' && !error.message.includes('Not attached to an active page'))) throw error
              })
            }
            break
          }
          case 'navigate': {
            const url = new URL(args.url)
            if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password) {
              throw new Error('Enter an HTTP or HTTPS address')
            }
            await page.goto(url.href, { waitUntil: 'domcontentloaded', timeout: 8000 })
            result.url = page.url()
            break
          }
          case 'back':
          case 'forward': {
            const options = { waitUntil: 'domcontentloaded', timeout: 8000 }
            if (operation === 'back') await page.goBack(options)
            else await page.goForward(options)
            break
          }
          case 'snapshot':
            Object.assign(result, {
              url: page.url(),
              snapshot: (await page.locator('body').ariaSnapshot()).slice(0, 24000),
            })
            break
          case 'click':
            if (args.selector) await page.locator(args.selector).click()
            else {
              const { width, height } = page.viewportSize()
              await page.mouse.click(args.x * width, args.y * height)
            }
            break
          case 'fill':
            await page.locator(args.selector).fill(args.text)
            break
          case 'text':
            await page.keyboard.insertText(args.text)
            break
          case 'key':
            await page.keyboard.press(args.key)
            break
          case 'scroll': {
            const { width, height } = page.viewportSize()
            await page.mouse.move(args.x * width, args.y * height)
            await page.mouse.wheel(args.dx, args.dy)
            break
          }
          default:
            throw new Error('Unsupported browser action')
        }
        result.url ??= page.url()
        await write(id, result)
      } catch {
        await write(id, { opened: Boolean(page && !page.isClosed()),
          error: 'Browser action failed. Check the address or page and try again.' })
      }
    }

    const input = createInterface({ input: process.stdin })
    for await (const line of input) {
      const task = handle(line)
      tasks.add(task)
      void task.then(() => tasks.delete(task), () => {
        tasks.delete(task)
        input.close()
      })
    }
    await Promise.allSettled(tasks)
  } finally {
    await context.close()
  }
}

async function write(id, result) {
  if (!process.stdout.write(JSON.stringify([id, result]) + '\n')) await once(process.stdout, 'drain')
}

main().catch(() => process.exitCode = 1)
