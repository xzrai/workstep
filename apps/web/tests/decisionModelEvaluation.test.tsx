import { installDomEnvironment } from './helpers/domEnv'
import test from 'node:test'
import assert from 'node:assert/strict'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { I18nProvider, localizeErrorDisplay, useLocaleStore } from '../src/i18n'
import DecisionModelEvaluation from '../src/components/DecisionModelEvaluation'
import { decisionModelsApi as api, type DecisionEvaluation, type DecisionDraft } from '../src/api/decisionModels'

useLocaleStore.setState({ locale: 'zh-CN', language: null })

const draft: DecisionDraft = { mode: 'remote', base_url: 'https://example.com', model: 'draft-model', api_key: null }
function job(state: DecisionEvaluation['state'] = 'completed'): DecisionEvaluation {
  return { id: 'test-job', state, completed: state === 'completed' ? 166 : 12, total: 166,
    suite: 'workstep-ui-commands/v1', mode: 'remote', model: 'draft-model', elapsed_ms: 3000, error: null,
    failures: [{ id: 'case', text: '切换模型', expected_ui: true, passed: false, probability: .8, error: false }],
    summary: { gate_raw_correct: 163, gate_raw_total: 166, gate_passed: 103, gate_ui_fallback: 23,
      gate_non_ui_passed: 0, errors: [], standard_complete: state === 'completed',
      gate_http_ms: { p50: 270, p95: 351 } } }
}

test('test starts a draft evaluation without saving, displays metrics and detail', async () => {
  const { window } = installDomEnvironment(); const root = createRoot(document.body.appendChild(document.createElement('div')))
  const original = { ...api }; const starts: DecisionDraft[] = []; let saves = 0
  api.evaluation = async () => null
  api.startEvaluation = async value => { starts.push(value); return job() }
  api.save = async () => { saves++; throw new Error('unexpected save') }
  try {
    await act(async () => root.render(<I18nProvider><DecisionModelEvaluation draft={draft} disabled={false} /></I18nProvider>))
    await act(async () => [...document.querySelectorAll<HTMLButtonElement>('button')].find(b => b.textContent === '测试')!.click())
    assert.equal(starts.length, 1); assert.equal(saves, 0)
    assert.deepEqual(starts[0], draft)
    assert.match(document.body.textContent!, /163\s*\/\s*166/)
    assert.match(document.body.textContent!, /270/)
    assert.match(document.body.textContent!, /23/)
    assert.match(document.body.textContent!, /切换模型/)
    assert.equal(document.querySelectorAll('.spin').length, 0)
  } finally { Object.assign(api, original); await act(async () => root.unmount()); await window.happyDOM.close() }
})

test('resumes active job progress and cancel stops loading without claiming completion', async () => {
  const { window } = installDomEnvironment(); const root = createRoot(document.body.appendChild(document.createElement('div')))
  const original = { ...api }; const cancelled: string[] = []; const busy: boolean[] = []
  api.evaluation = async () => job('running')
  api.cancelEvaluation = async id => { cancelled.push(id); return job('cancelled') }
  try {
    await act(async () => root.render(<I18nProvider><DecisionModelEvaluation draft={draft} disabled={false} onRunningChange={value => busy.push(value)} /></I18nProvider>))
    assert.match(document.body.textContent!, /12\s*\/\s*166/)
    assert.equal(document.querySelector('progress')?.getAttribute('value'), '12')
    assert.ok(busy.includes(true))
    await act(async () => [...document.querySelectorAll<HTMLButtonElement>('button')].find(b => b.textContent === '取消测试')!.click())
    assert.deepEqual(cancelled, ['test-job'])
    assert.match(document.body.textContent!, /已取消/)
    assert.doesNotMatch(document.body.textContent!, /测试完成/)
    assert.equal(busy.at(-1), false)
  } finally { Object.assign(api, original); await act(async () => root.unmount()); await window.happyDOM.close() }
})

test('leaving the page ignores stale responses and never cancels a host job implicitly', async () => {
  const { window } = installDomEnvironment(); const root = createRoot(document.body.appendChild(document.createElement('div')))
  const original = { ...api }; let resolve!: (value: DecisionEvaluation | null) => void; let cancelled = 0
  api.evaluation = async () => new Promise(r => { resolve = r })
  api.cancelEvaluation = async () => { cancelled++; return job('cancelled') }
  try {
    await act(async () => root.render(<I18nProvider><DecisionModelEvaluation draft={draft} disabled={false} /></I18nProvider>))
    await act(async () => root.unmount())
    await act(async () => resolve(job('running')))
    assert.equal(cancelled, 0)
    assert.equal(document.body.textContent, '')
  } finally { Object.assign(api, original); await window.happyDOM.close() }
})

test('changing the selected model clears a completed result', async () => {
  const { window } = installDomEnvironment(); const root = createRoot(document.body.appendChild(document.createElement('div')))
  const original = { ...api }
  api.evaluation = async () => job()
  try {
    await act(async () => root.render(<I18nProvider><DecisionModelEvaluation draft={draft} disabled={false} /></I18nProvider>))
    assert.match(document.body.textContent!, /测试完成/)
    await act(async () => root.render(<I18nProvider><DecisionModelEvaluation draft={{ ...draft, model: 'another-model' }} disabled={false} /></I18nProvider>))
    assert.doesNotMatch(document.body.textContent!, /测试完成/)
    assert.equal(document.querySelectorAll('progress').length, 0)
  } finally { Object.assign(api, original); await act(async () => root.unmount()); await window.happyDOM.close() }
})

test('evaluation API errors use localized product messages', () => {
  assert.equal(localizeErrorDisplay('A decision model operation is already running'), '决策模型操作正在进行中')
  assert.equal(localizeErrorDisplay('Decision evaluation was not found'), '未找到决策模型测试')
})

test('hierarchy results show full ordered plan scores and stage failures', async () => {
  const { window } = installDomEnvironment(); const root = createRoot(document.body.appendChild(document.createElement('div')))
  const original = { ...api }
  const result = job()
  Object.assign(result.summary, {
    ui_full_plan: { correct: 90, total: 126 }, single_full_plan: { correct: 80, total: 105 },
    multi_full_plan: { correct: 10, total: 21 }, wrong_ready_plans: 2,
    hierarchy_stages: {
      category: { correct: 180, total: 280, attempted: 220 }, command: { correct: 100, total: 154, attempted: 130 },
      option: { correct: 20, total: 30, attempted: 25 }, end: { correct: 95, total: 126, attempted: 110 },
      count: { correct: 96, total: 126, attempted: 103 },
    }, all_case_chain_ms: { p50: 1000, p95: 2500 },
  })
  Object.assign(result.failures[0], { stage: 'category', stop_reason: 'unknown',
    expected_steps: [{ command_id: 'chat.model.select', option: 'gpt61' }], recognized_steps: [],
    trace: [{ stage: 'category', slot: 0, choice: '__unknown__', probability: .95, elapsed_ms: 200 }],
  })
  api.evaluation = async () => result
  try {
    await act(async () => root.render(<I18nProvider><DecisionModelEvaluation draft={draft} disabled={false} /></I18nProvider>))
    assert.match(document.body.textContent!, /完整计划/)
    assert.match(document.body.textContent!, /90\s*\/\s*126/)
    assert.match(document.body.textContent!, /10\s*\/\s*21/)
    assert.match(document.body.textContent!, /大类/)
    assert.match(document.body.textContent!, /chat\.model\.select/)
    assert.match(document.body.textContent!, /__unknown__/)
    assert.doesNotMatch(document.body.textContent!, /非指令误放行 · 80%/)
  } finally { Object.assign(api, original); await act(async () => root.unmount()); await window.happyDOM.close() }
})

test('count-first results show the count stage without an end stage', async () => {
  const { window } = installDomEnvironment(); const root = createRoot(document.body.appendChild(document.createElement('div')))
  const original = { ...api }; const result = job()
  result.summary.hierarchy_stages = {
    count: { correct: 100, total: 126, attempted: 103 }, category: { correct: 120, total: 159, attempted: 140 },
  }
  Object.assign(result.failures[0], { stop_reason: 'count_complete', passed: true,
    trace: [{ stage: 'count', slot: 0, choice: '2', probability: .95, elapsed_ms: 200 }] })
  api.evaluation = async () => result
  try {
    await act(async () => root.render(<I18nProvider><DecisionModelEvaluation draft={draft} disabled={false} /></I18nProvider>))
    assert.match(document.body.textContent!, /数量正确/)
    assert.match(document.body.textContent!, /100\s*\/\s*126/)
    assert.doesNotMatch(document.body.textContent!, /结束判断/)
    assert.match(document.querySelector('.decision-evaluation li')?.textContent ?? '', /计划不匹配/)
  } finally { Object.assign(api, original); await act(async () => root.unmount()); await window.happyDOM.close() }
})
