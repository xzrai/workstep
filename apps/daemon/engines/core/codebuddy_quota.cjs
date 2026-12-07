// The browser owns the WorkBuddy web session. Only credit amounts leave this process.
const { createRequire } = require('node:module')
const { extname } = require('node:path')
const { mkdir } = require('node:fs/promises')
const { setTimeout: delay } = require('node:timers/promises')

const [driver, executablePath, profile, mode] = process.argv.slice(2)
const { chromium } = extname(driver) ? createRequire(driver)('playwright') : require(driver)
const origin = 'https://www.workbuddy.cn'
const usagePage = `${origin}/profile/plans-usage`
const summary = `${origin}/billing/meter/get-user-resource-summary`

async function readSummary(context) {
  const response = await context.request.post(summary, {
    data: {}, headers: { origin, referer: usagePage }, maxRedirects: 0, timeout: 6000,
  })
  try {
    if (response.status() === 401) return { status: 'unauthenticated' }
    if (response.status() === 429) return { status: 'rate_limited' }
    if (!response.ok()) return { status: 'unavailable' }
    const body = await response.body()
    if (body.length > 64 * 1024) return { status: 'invalid_report' }
    const data = JSON.parse(body)
    if (data?.code !== 0 || !Array.isArray(data?.data?.Packages)) return { status: 'invalid_report' }
    const packages = data.data.Packages.filter(item => item?.CapacityUnit === 'credits').map(item => ({
      CapacityUnit: 'credits', CycleRemainCapacity: item.CycleRemainCapacity,
    }))
    return { code: 0, data: { Packages: packages } }
  } finally {
    await response.dispose()
  }
}

async function signIn(context) {
  const page = context.pages()[0] || await context.newPage()
  await page.goto(usagePage, { waitUntil: 'domcontentloaded', timeout: 15000 })
  let checkedCookies
  while (!page.isClosed()) {
    if (page.url().startsWith(`${origin}/profile/`)) {
      const cookies = await context.cookies(summary)
      const snapshot = JSON.stringify(cookies)
      if (snapshot !== checkedCookies) {
        const report = await readSummary(context)
        if (report.code === 0) return { status: 'authenticated' }
        if (report.status !== 'unauthenticated') return report
        checkedCookies = snapshot
      }
    }
    await delay(1500)
  }
  return { status: 'unauthenticated' }
}

async function main() {
  await mkdir(profile, { recursive: true, mode: 0o700 })
  const context = await chromium.launchPersistentContext(profile, {
    headless: mode !== 'login', executablePath, acceptDownloads: false, timeout: 8000,
    // WorkBuddy uses session cookies; Chromium otherwise drops them when this profile closes.
    args: ['--restore-last-session'],
    chromiumSandbox: !(process.platform === 'linux' && process.getuid() === 0),
  })
  const stop = () => void context.close().catch(() => {})
  process.once('SIGTERM', stop)
  try {
    return mode === 'login' ? await signIn(context) : await readSummary(context)
  } finally {
    await context.close().catch(() => {})
    process.removeListener('SIGTERM', stop)
  }
}

main().then(result => process.stdout.write(JSON.stringify(result))).catch(() => { process.exitCode = 1 })
