// Dedicated child process. Only the daemon can send this process commands.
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
    args: ['--restore-last-session', '--renderer-process-limit=4', '--disk-cache-size=67108864'],
    executablePath, headless: true,
    chromiumSandbox: !(process.platform === 'linux' && process.getuid() === 0),
  })
  try {
    const preparePage = page => {
      page.setDefaultTimeout(5000)
      return page
    }
    const newPage = async () => preparePage(await context.newPage())
    const [existing, ...extraPages] = context.pages()
    await Promise.all(extraPages.map(page => page.close()))
    let page = existing ? preparePage(existing) : await newPage()
    let creatingPage = false
    context.on('page', popup => {
      if (!creatingPage && popup !== page) void popup.close().catch(() => {})
    })
    const input = createInterface({ input: process.stdin })
    for await (const line of input) {
      try {
        if (page.isClosed()) {
          creatingPage = true
          try {
            page = await newPage()
          } finally {
            creatingPage = false
          }
        }
        const [operation, args, resumeUrl] = JSON.parse(line)
        if (resumeUrl && page.url() !== resumeUrl) {
          await page.goto(resumeUrl, { waitUntil: 'domcontentloaded', timeout: 8000 }).catch(() => {})
        }
        const result = {}
        switch (operation) {
          case 'frame': {
            const options = { type: 'jpeg', quality: 65, timeout: 3000, scale: 'css' }
            const bytes = await page.screenshot(options).catch(async error => {
              // Navigation can detach the old page from the screenshot command.
              if (!error.message.includes('Not attached to an active page') || page.isClosed()) throw error
              await page.waitForLoadState('domcontentloaded', { timeout: 3000 })
              return page.screenshot(options)
            })
            Object.assign(result, viewport, { url: page.url(), image: bytes.toString('base64') })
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
          case 'snapshot':
            Object.assign(result, {
              url: page.url(),
              snapshot: (await page.locator('body').ariaSnapshot()).slice(0, 24000),
            })
            break
          case 'click':
            if (args.selector) await page.locator(args.selector).click()
            else await page.mouse.click(args.x * viewport.width, args.y * viewport.height)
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
          case 'scroll':
            await page.mouse.move(args.x * viewport.width, args.y * viewport.height)
            await page.mouse.wheel(args.dx, args.dy)
            break
          default:
            throw new Error('Unsupported browser action')
        }
        await write(result)
      } catch {
        await write({ error: 'Browser action failed. Check the address or page and try again.' })
      }
    }
  } finally {
    await context.close()
  }
}

async function write(result) {
  if (!process.stdout.write(JSON.stringify(result) + '\n')) await once(process.stdout, 'drain')
}

main().catch(() => process.exitCode = 1)
