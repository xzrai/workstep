import './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { Window } from 'happy-dom'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import NodeConfigPanel from '../src/components/NodeConfigPanel'
import { loadCanvasData, type StepNodeData } from '../src/components/flowCanvasData'
import { I18nProvider, useLocaleStore } from '../src/i18n'

test('reuse success defaults off and survives both workflow formats', () => {
  for (const raw of [
    { nodes: [{ id: 1, type: 'branch', reuseSuccess: true }], connections: [] },
    { steps: [{ key: 'branch', reuseSuccess: true }] },
  ]) assert.equal(loadCanvasData(raw).nodes[0].reuseSuccess, true)
  assert.equal(Boolean(loadCanvasData({ nodes: [{ id: 1, type: 'branch' }] }).nodes[0].reuseSuccess), false)
})

test('step execution settings save reuse success explicitly, with direct-trigger help', async () => {
  const window = new Window({ url: 'http://localhost/' })
  Object.assign(globalThis, { window, document: window.document, navigator: window.navigator,
    HTMLElement: window.HTMLElement, IS_REACT_ACT_ENVIRONMENT: true,
    fetch: async () => new Response(JSON.stringify({ models: [] }), { status: 200 }) })
  useLocaleStore.getState().setLocale('zh-CN')
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const saved: StepNodeData[] = []
  const node = loadCanvasData({ nodes: [{ id: 1, type: 'branch', title: '分支名确定', outputs: [{ name: 'branch', type: 'md' }] }] }).nodes[0]
  const noop = () => {}
  try {
    await act(async () => root.render(<I18nProvider><NodeConfigPanel node={node}
      unavailableKeys={[]} engines={[]} enginesLoading={false} enginesError="" defaultExecutionEngine=""
      onValidationChange={noop} onDraftChange={noop} onDirtyChange={noop}
      onSave={(value) => saved.push(value)} onRequestDelete={noop} onClose={noop} /></I18nProvider>))
    const sections = [...container.querySelectorAll('.flow-node-config-section')]
    assert.equal(sections.length, 6, 'basic info, prompt, artifacts, engine, return routing and review have separate sections')
    for (const [index, label] of ['基本信息', '提示词', '输入产物', '引擎', '返回线', '步骤审核'].entries()) {
      assert.ok(sections[index]?.querySelector('.flow-node-config-section-title')?.textContent?.includes(label), `${label} has a prominent section title`)
    }
    const checkbox = container.querySelector<HTMLInputElement>('#step-reuse-success')
    assert.ok(checkbox)
    const keyRow = container.querySelector('#step-type')?.parentElement
    assert.ok(keyRow?.contains(checkbox), 'both execution settings share the step identifier row')
    assert.match(keyRow.textContent || '', /自动开始/)
    const help = container.querySelector<HTMLElement>('#step-reuse-success-help')
    assert.ok(help && !help.hidden, 'reuse guidance is visible without hovering')
    assert.match(help.textContent || '', /同一任务/)
    assert.match(help.textContent || '', /返工、@ 或指定执行仍会重跑/)
    assert.equal(container.querySelector('#step-type-help')?.textContent, '流程内唯一')
    assert.equal(checkbox.checked, false)
    assert.match(container.textContent || '', /成功后复用/)
    assert.match(container.textContent || '', /返工/)
    await act(async () => checkbox.click())
    const save = [...container.querySelectorAll('button')].find(button => button.textContent?.includes('暂存'))
    assert.ok(save)
    const templateButtons = [...container.querySelectorAll<HTMLButtonElement>('.step-prompt-template-button')]
    assert.equal(templateButtons.length, 9)
    await act(async () => templateButtons[4].click())
    const prompt = container.querySelector<HTMLTextAreaElement>('.step-prompt-input textarea')!
    assert.equal(templateButtons[4].textContent, '任务标题')
    assert.equal(prompt.value, '{task_title}')
    prompt.setSelectionRange(0, 0)
    await act(async () => templateButtons[1].click())
    assert.equal(prompt.value, '{trigger_name}{task_title}')
    assert.equal(prompt.selectionStart, '{trigger_name}'.length)
    await act(async () => save.click())
    assert.equal(saved.at(-1)?.reuseSuccess, true)
    assert.equal(saved.at(-1)?.prompt, '{trigger_name}{task_title}')
    await act(async () => checkbox.click())
    await act(async () => save.click())
    assert.equal(saved.at(-1)?.reuseSuccess, false)
    await act(async () => root.render(<I18nProvider><NodeConfigPanel node={node} lockedSource={node}
      unavailableKeys={[]} engines={[]} enginesLoading={false} enginesError="" defaultExecutionEngine=""
      onValidationChange={noop} onDraftChange={noop} onDirtyChange={noop}
      onSave={(value) => saved.push(value)} onRequestDelete={noop} onClose={noop} /></I18nProvider>))
    const automatic = container.querySelector<HTMLInputElement>('.node-execution-settings-toggle input')!
    assert.equal(automatic.disabled, false, 'task-local automatic start is editable while identity remains protected')
    assert.equal(container.querySelector<HTMLInputElement>('#step-type')?.disabled, true)
    await act(async () => automatic.click())
    assert.equal(saved.at(-1)?.autoStart, false)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})
