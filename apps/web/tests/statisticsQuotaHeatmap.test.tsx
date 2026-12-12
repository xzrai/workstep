import assert from 'node:assert/strict'
import test from 'node:test'
import { Window } from 'happy-dom'
import { act } from 'react'
import { createRoot } from 'react-dom/client'

import StatisticsHeatmapPanel, { QuotaUsageDetail } from '../src/components/StatisticsHeatmapPanel'
import { I18nProvider } from '../src/i18n'


function render(node: React.ReactNode) {
  const window = new Window({ url: 'http://localhost/' })
  Object.assign(globalThis, {
    window, document: window.document, navigator: window.navigator,
    HTMLElement: window.HTMLElement, IS_REACT_ACT_ENVIRONMENT: true,
  })
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  return {
    text: () => container.textContent || '',
    container,
    unmount: async () => { await act(async () => root.unmount()); await window.happyDOM.close() },
    render: async () => act(async () => { root.render(<I18nProvider>{node}</I18nProvider>) }),
  }
}

const row = (overrides: Record<string, unknown> = {}) => ({
  provider_id: 'acc-1', engine: 'codebuddy', name: 'WorkBuddy', sample_count: 4,
  percent_points_used: null, credits_used: null, credit_unit: null,
  amount_used: null, amount_unit: null, ...overrides,
})


test('detail lists every provider with all three units side by side', async () => {
  const view = render(
    <QuotaUsageDetail rows={[
      { day: '2026-12-01', row: row({ credits_used: 12.5, credit_unit: 'credits' }) },
      { day: '2026-12-02', row: row({ provider_id: 'acc-2', engine: 'codex', name: 'Codex', percent_points_used: 34 }) },
      { day: '2026-12-02', row: row({ provider_id: 'acc-3', engine: 'codex', name: 'Codex CLI', amount_used: 42, amount_unit: 'requests' }) },
    ]} />,
  )
  try {
    await view.render()
    const text = view.text()
    assert.match(text, /2026-12-01/)
    assert.match(text, /12\.5 credits/)
    assert.match(text, /34/)
    assert.match(text, /42 requests/)
    // Percent points, credits and limits never appear as a single total.
    assert.doesNotMatch(text, /合计|Total/)
  } finally {
    await view.unmount()
  }
})


test('absent units render as an em dash rather than a zero', async () => {
  const view = render(<QuotaUsageDetail rows={[{ day: '2026-12-01', row: row() }]} />)
  try {
    await view.render()
    assert.equal(view.text().match(/—/g)?.length, 3)
  } finally {
    await view.unmount()
  }
})


test('no recorded quota states so instead of an empty table', async () => {
  const view = render(<QuotaUsageDetail rows={[]} />)
  try {
    await view.render()
    assert.match(view.text(), /暂无额度记录/)
    assert.equal(view.container.querySelector('table') === null, true)
  } finally {
    await view.unmount()
  }
})


test('the quota layer is hidden when only host-wide quota is available', async () => {
  // Account quota is not project-scoped, so a drilldown must not offer a tab
  // that would show host-wide consumption beside project figures.
  const view = render(
    <StatisticsHeatmapPanel activity={[{ date: '2026-12-01', count: 1, tokens: 0 }]}
      period={{ start: '2026-11-02T00:00:00Z', end: '2026-12-02T00:00:00Z', timezone: 'UTC' }}
      range="30d" quotaAvailable={false} />,
  )
  try {
    await view.render()
    const tabs = [...view.container.querySelectorAll('[role="tab"]')].map(button => button.textContent)
    assert.deepEqual(tabs, ['使用活跃情况'])
  } finally {
    await view.unmount()
  }
})
