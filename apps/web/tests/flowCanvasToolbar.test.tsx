import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import { FlowCanvasWorkspaceToolbar, FlowCanvasEditTools } from '../src/components/FlowCanvasToolbar'

test('workspace header keeps save and debug actions while floating tools own editing', async () => {
  const { window } = installDomEnvironment()
  const host = document.body.appendChild(document.createElement('div')), root = createRoot(host)
  const calls: string[] = []
  const actions = {
    onTemplates: () => calls.push('templates'), onExport: () => calls.push('export'), onImport: () => calls.push('import'),
    onLayout: () => calls.push('layout'), onAddStep: () => calls.push('step'), onAddDispatch: () => calls.push('dispatch'),
    onBookmark: () => calls.push('bookmark'), onCopy: () => calls.push('copy'),
  }
  const click = async (label: string) => {
    const button = [...document.querySelectorAll<HTMLButtonElement>('button')].find(b => b.textContent?.trim().replace(/^[⬇⬆]\s*/, '') === label || b.getAttribute('aria-label') === label)
    assert.equal(Boolean(button), true, label)
    await act(async () => button!.click())
  }
  try {
    useLocaleStore.setState({locale:'zh-CN'})
    const render = (readOnly = false) => <I18nProvider>
      <FlowCanvasWorkspaceToolbar title={<span>推广流程</span>} mid={<button>流程助手</button>} right={<button>调试</button>} dirty readOnly={readOnly}
        actions={actions} onSave={() => calls.push('save')} onDebugHistory={() => calls.push('history')} />
      {!readOnly && <div data-canvas-tools><FlowCanvasEditTools actions={actions} workspace /></div>}
    </I18nProvider>
    await act(async () => root.render(render()))
    const header = host.querySelector('.flow-canvas-toolbar--workspace')!
    assert.match(header.textContent || '', /推广流程.*流程助手.*未保存.*调试.*保存/)
    assert.equal(header.querySelector('.flow-canvas-workspace-context')?.textContent, '推广流程流程助手')
    assert.equal(header.querySelector('.flow-canvas-workspace-actions')?.textContent?.includes('流程助手'), false)
    assert.equal(header.textContent?.includes('添加步骤'), false)
    await click('保存'); await click('更多操作'); await click('调试历史')
    await click('更多操作'); await click('流程模板')
    await click('添加步骤')
    assert.deepEqual(['plus', 'workflow', 'bookmark', 'copy'].map(name => Boolean(document.querySelector(`[role="menuitem"] svg.lucide-${name}`))), [true, true, true, true])
    await click('+ 流程步骤')
    await click('JSON'); await click('导出 JSON')
    assert.deepEqual(calls, ['save','history','templates','dispatch','export'])
    await click('更多操作')
    await act(async () => document.querySelector('[role="menu"]')!.dispatchEvent(new window.KeyboardEvent('keydown', { key:'Escape', bubbles:true })))
    assert.equal(document.querySelector('[role="menu"]') === null, true)
    // Read-only mode still exposes history, but has no mutation controls.
    await act(async () => root.render(render(true)))
    assert.equal([...host.querySelectorAll('button')].some(b => b.textContent?.trim() === '保存'), false)
    await click('更多操作')
    assert.equal([...document.querySelectorAll('button')].some(b => b.textContent?.trim() === '流程模板'), false)
  } finally { await act(async () => root.unmount()); host.remove(); await window.happyDOM.close() }
})
