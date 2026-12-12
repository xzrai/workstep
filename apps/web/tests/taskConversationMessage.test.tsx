import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import TaskConversationMessage from '../src/components/TaskConversationMessage'

test('mobile coordinator handoff keeps a text session ID button in the status row', async () => {
  const { window } = installDomEnvironment()
  window.innerWidth = 390
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const previousLocale = useLocaleStore.getState().locale
  useLocaleStore.getState().setLocale('zh-CN')
  try {
    for (const [run_status, label] of [['running', '正在智能交接'], ['succeeded', '已智能交接']]) {
      await act(async () => root.render(<I18nProvider><TaskConversationMessage
        message={{ id: 'handoff', role: 'assistant', channel: 'coordinator',
          content: run_status === 'succeeded' ? '已继续处理' : '', run_status,
          events: [
            { type: 'CUSTOM', name: 'workstep.session_started', value: { session_id: 'engine-session' } },
            ...(run_status === 'running' ? [{ type: 'CUSTOM', name: 'workstep.coordinator_handoff' }] : []),
          ],
          event_detail: run_status === 'succeeded' ? { coordinator_handoff: true } : undefined }}
        task={null} steps={[]} stepProgress={[]} reviews={[]} artifacts={[]}
        latestStepMessageIds={new Map()} latestExecutionMessageIds={new Map()}
        locale="zh-CN" canChat={false} onOpenArtifact={() => {}}
        sessionIdForStep={() => null} stepLastRef={{ current: {} }}
      /></I18nProvider>))
      assert.equal(container.querySelector('.process-trace-session-summary .coordinator-handoff-status')?.textContent, label)
      assert.equal(Boolean(container.querySelector('.coordinator-handoff-status [aria-hidden="true"]')), run_status === 'running')
      const sessionButton = container.querySelector<HTMLButtonElement>('.message-meta-details .chat-message-action--id')
      assert.equal(sessionButton?.textContent, '会话 ID')
      await act(async () => sessionButton?.click())
      assert.match(container.querySelector('.msg-id-popover')?.textContent || '', /engine-session/)
    }
  } finally {
    await act(async () => root.unmount())
    useLocaleStore.getState().setLocale(previousLocale)
    container.remove()
    await window.happyDOM.close()
  }
})

test('stopped thinking-only history keeps the shared footer and persisted summary', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(<I18nProvider><TaskConversationMessage
      message={{ id: 'thinking', role: 'assistant', channel: 'execution', step_key: 'build',
        content: '', run_status: 'cancelled', engine: 'codex', model: 'saved-model',
        event_detail: { thought_characters: 400, event_count: 2 },
        created_at: '2026-01-01T00:00:00Z' }}
      task={null} steps={[{ key: 'build', label: 'Build', color: '#123456', prompt: '', inputs: [], outputs: [] }]}
      stepProgress={[]} reviews={[]} artifacts={[]}
      latestStepMessageIds={new Map()} latestExecutionMessageIds={new Map()}
      locale="zh-CN" canChat={false} onOpenArtifact={() => {}}
      sessionIdForStep={() => null} stepLastRef={{ current: {} }}
    /></I18nProvider>))
    const footer = container.querySelector('.message-response-footer')
    assert.ok(footer)
    assert.match(footer.textContent || '', /Codex CLI/)
    assert.match(footer.textContent || '', /saved-model/)
    assert.match(footer.textContent || '', /100/)
  } finally {
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('a task user message keeps its content and last-message step anchor', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const lastMessages: Record<string, HTMLDivElement | null> = {}
  try {
    await act(async () => root.render(<I18nProvider><TaskConversationMessage
      message={{ id: 'message', role: 'user', channel: 'execution', step_key: 'build',
        content: 'Please build this', created_at: '2026-01-01T00:00:00Z' }}
      task={null} steps={[{ key: 'build', label: 'Build', color: '#123456',
        prompt: '', inputs: [], outputs: [] }]}
      stepProgress={[]} reviews={[]} artifacts={[]}
      latestStepMessageIds={new Map()} latestExecutionMessageIds={new Map()}
      locale="en-US" canChat={false} onOpenArtifact={() => {}}
      sessionIdForStep={() => null} stepLastRef={{ current: lastMessages }}
    /></I18nProvider>))
    assert.match(container.textContent || '', /Please build this/)
    assert.ok(container.querySelector('[data-step-last-message="build"]') === lastMessages.build)
  } finally {
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('a coordinator step instruction uses the coordinator identity and assistant layout', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(<I18nProvider><TaskConversationMessage
      message={{ id: 'dispatch', role: 'user', author_type: 'coordinator',
        author_name: '协调助手', channel: 'execution', step_key: 'build',
        content: '按要求执行构建', run_status: 'completed', created_at: '2026-01-01T00:00:00Z' }}
      task={null} steps={[{ key: 'build', label: 'Build', color: '#123456',
        prompt: '', inputs: [], outputs: [] }]}
      stepProgress={[]} reviews={[]} artifacts={[]}
      latestStepMessageIds={new Map()} latestExecutionMessageIds={new Map()}
      locale="zh-CN" canChat={false} onOpenArtifact={() => {}}
      sessionIdForStep={() => null} stepLastRef={{ current: {} }}
    /></I18nProvider>))
    const row = container.querySelector<HTMLElement>('.chat-message-row')!
    assert.equal(row.style.alignSelf, 'flex-start')
    assert.match(container.textContent || '', /按要求执行构建/)
    assert.match(container.querySelector('.chat-message-avatar-anchor [aria-label]')?.getAttribute('aria-label') || '', /协调|Coordinator/)
    assert.ok(container.querySelector('.robot-avatar') === null, 'task coordinator identity stays unchanged')
    const header = container.querySelector('.task-dispatch-header')!
    assert.ok(header, 'coordinator instructions have a single metadata row')
    assert.match(header.querySelector('.task-dispatch-header-identity')?.textContent || '', /(?:协调|Coordinator).*@Build/)
    assert.match(header.querySelector('.task-dispatch-header-time')?.textContent || '', /\d{2}:\d{2}:\d{2}/)
    assert.equal(header.querySelector('.task-message-target-tag')?.textContent, '@Build')
    assert.doesNotMatch(header.textContent || '', /按要求执行构建/)
  } finally {
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('task assistant replies retain the stage avatar while running and after completion', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    for (const run_status of ['running', 'completed']) {
      await act(async () => root.render(<I18nProvider><TaskConversationMessage
        message={{ id: 'reply', role: 'assistant', channel: 'execution', step_key: 'build',
          content: '执行构建', run_status, created_at: '2026-01-01T00:00:00Z' }}
        task={null} steps={[{ key: 'build', label: 'Build', color: '#123456', prompt: '', inputs: [], outputs: [] }]}
        stepProgress={[]} reviews={[]} artifacts={[]}
        latestStepMessageIds={new Map()} latestExecutionMessageIds={new Map()}
        locale="en-US" canChat={false} onOpenArtifact={() => {}}
        sessionIdForStep={() => null} stepLastRef={{ current: {} }}
      /></I18nProvider>))
      assert.ok(container.querySelector('.robot-avatar') === null)
      assert.ok(container.querySelector('.chat-message-avatar')?.textContent?.trim())
    }
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('review-channel instructions preserve their text and do not impersonate review results', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    for (const author_type of ['coordinator', 'user']) {
      for (const reviews of [[], [{ id: 'review', step_key: 'build', mode: 'manual',
        status: 'approved', decision: 'approve', decision_comment: '审核结果原文' }]]) {
        await act(async () => root.render(<I18nProvider><TaskConversationMessage
          message={{ id: 'dispatch', role: 'user', author_type, channel: 'review', step_key: 'build',
            content: '评审结束后合并并推送', created_at: '2026-01-01T00:00:00Z' }}
          task={null} steps={[{ key: 'build', label: 'Build', color: '#123456', prompt: '', inputs: [], outputs: [] }]}
          stepProgress={[]} reviews={reviews} artifacts={[]}
          latestStepMessageIds={new Map()} latestExecutionMessageIds={new Map()}
          locale="zh-CN" canChat={false} onOpenArtifact={() => {}}
          sessionIdForStep={() => null} stepLastRef={{ current: {} }}
        /></I18nProvider>))
        assert.match(container.textContent || '', /评审结束后合并并推送/)
        assert.doesNotMatch(container.textContent || '', /人工审核|Manual review|审核结果原文/i)
        assert.ok(container.querySelector('[title="Review"]') === null)
      }
    }
    await act(async () => root.render(<I18nProvider><TaskConversationMessage
      message={{ id: 'review-output', role: 'assistant', channel: 'review', step_key: 'build',
        engine: 'codex', content: '实际审核结果', created_at: '2026-01-01T00:00:00Z' }}
      task={null} steps={[{ key: 'build', label: 'Build', color: '#123456', prompt: '', inputs: [], outputs: [] }]}
      stepProgress={[]} reviews={[]} artifacts={[]}
      latestStepMessageIds={new Map()} latestExecutionMessageIds={new Map()}
      locale="zh-CN" canChat={false} onOpenArtifact={() => {}}
      sessionIdForStep={() => null} stepLastRef={{ current: {} }}
    /></I18nProvider>))
    assert.match(container.textContent || '', /实际审核结果/)
    assert.ok(container.querySelector('[title="Review"]'))
  } finally {
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('historical step messages never show the next step model as their execution model', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(<I18nProvider><TaskConversationMessage
      message={{ id: 'first-run', role: 'assistant', channel: 'execution', step_key: 'first',
        content: 'Done', run_status: 'succeeded', engine: 'claude', model: 'first-model' }}
      task={null} steps={[{ key: 'first', label: 'First', model: 'first-model' },
        { key: 'second', label: 'Second', model: 'second-model' }]}
      executionStepModel="second-model" activeStep={{ key: 'second', model: 'second-model' }}
      stepProgress={[]} reviews={[]} artifacts={[]}
      latestStepMessageIds={new Map()} latestExecutionMessageIds={new Map()}
      locale="en-US" canChat={false} onOpenArtifact={() => {}}
      sessionIdForStep={() => null} stepLastRef={{ current: {} }}
    /></I18nProvider>))
    const footer = container.querySelector('.message-response-footer')?.textContent ?? ''
    assert.match(footer, /first-model/)
    assert.doesNotMatch(footer, /second-model/)
  } finally {
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})
