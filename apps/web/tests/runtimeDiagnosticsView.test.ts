import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'

test('diagnostics keep clearing in the footer and preserve tab and confirmation interactions', async () => {
  const { window } = installDomEnvironment()
  const root = window.document.createElement('div')
  window.document.body.append(root)
  let cleared = 0
  runInNewContext(readFileSync(new URL('../../desktop/src/runtime-diagnostics-view.js', import.meta.url), 'utf8'), {
    window, Option: window.Option, setInterval: () => 1, clearInterval() {},
  })
  const view = window as any
  view.workstepRuntimeDiagnostics = { filterLogs: (logs: unknown[]) => logs, levels: [], buildReport() {}, describeContext() {} }
  const dispose = view.mountWorkstepDiagnostics(root, {
    read: async () => ({ logs: [], performance: {}, available: true }),
    clear: async () => { cleared++; return true },
  })
  try {
    await new Promise(resolve => setTimeout(resolve, 0))
    assert.deepEqual(Array.from(root.querySelectorAll('.rd-filters input, .rd-filters select'), item => item.getAttribute('aria-label')),
      ['日志来源', '日志级别', '日志时间', '搜索日志'])
    const clear = root.querySelector<HTMLButtonElement>('[data-action=clear]')!
    assert.equal(Boolean(clear.closest('.rd-footer')), true)
    assert.equal(Boolean(root.querySelector('.rd-filters [data-action=clear]')), false)
    clear.click()
    assert.equal(root.querySelector<HTMLElement>('.rd-clear-confirm')!.hidden, false)
    root.querySelector<HTMLButtonElement>('[data-action=cancel-clear]')!.click()
    assert.equal(cleared, 0)
    clear.click()
    root.querySelector<HTMLButtonElement>('[data-action=confirm-clear]')!.click()
    await new Promise(resolve => setTimeout(resolve, 0))
    assert.equal(cleared, 1)
    const tabs = root.querySelectorAll<HTMLButtonElement>('[role=tab]')
    tabs[0].dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
    assert.equal(tabs[1].getAttribute('aria-selected'), 'true')
    assert.equal(root.querySelector<HTMLElement>('#rd-logs')!.hidden, true)
    assert.equal(root.querySelector<HTMLElement>('#rd-performance')!.hidden, false)
    assert.equal(window.document.activeElement === tabs[1], true)
  } finally {
    dispose()
    await window.happyDOM.close()
  }
})

test('diagnostics header shows client version above tabs when environment.version is provided', async () => {
  for (const [raw, expected] of [
    ['WorkStep APK 1.0.88 (89)', 'WorkStep APK 1.0.88 (89)'],
    ['0.1.32', 'v0.1.32'],
  ] as const) {
    const { window } = installDomEnvironment()
    const root = window.document.createElement('div')
    window.document.body.append(root)
    runInNewContext(readFileSync(new URL('../../desktop/src/runtime-diagnostics-view.js', import.meta.url), 'utf8'), {
      window, Option: window.Option, setInterval: () => 1, clearInterval() {},
    })
    const view = window as any
    view.workstepRuntimeDiagnostics = { filterLogs: (logs: unknown[]) => logs, levels: [], buildReport() {}, describeContext() {} }
    const dispose = view.mountWorkstepDiagnostics(root, {
      read: async () => ({ logs: [], performance: {}, available: true, environment: { version: raw } }),
    })
    try {
      await new Promise(resolve => setTimeout(resolve, 0))
      const versionEl = root.querySelector<HTMLElement>('.rd-version')
      assert.ok(versionEl !== null)
      assert.equal(versionEl.hidden, false)
      assert.equal(versionEl.textContent, expected)
      assert.equal(versionEl.nextElementSibling?.classList.contains('rd-tabs'), true)
    } finally {
      dispose()
      await window.happyDOM.close()
    }
  }
})
