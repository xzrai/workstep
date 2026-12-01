import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import ChatWorkspace from '../src/pages/ChatWorkspace'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import { useProjectStore } from '../src/stores/projectStore'
import { useChatListStore } from '../src/stores/chatSessionStore'
import { useUserSettingsStore } from '../src/stores/userSettingsStore'
import type { RoundtableSnapshot } from '../src/api/roundtable'

test('roundtable deep link uses its own history and routes host, member and pending drafts', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  useUserSettingsStore.setState({ userName: '陈晨' })
  window.happyDOM.setWindowSize({ width: 1280, height: 900 })
  const project = { id: 'project-r', name: 'Roundtable project', path: '/project-r', workflows: [], type: 'local' as const }
  useProjectStore.setState({ projects: [project], activeProject: project })
  useChatListStore.setState({ sessionsByProject: {}, listLoadingByProject: {}, listErrorByProject: {} })
  const snapshot: RoundtableSnapshot = {
    session_id: 'table-a', title: '归档方案', paused: false,
    members: [
      { id: 'host', name: '主持人', role: 'host', prompt: '', version: 0 },
      { id: 'dev', name: '研发', role: 'engineering', prompt: '', version: 0, model: 'demo' },
      { id: 'review', name: '评审', role: 'expert', prompt: '', version: 0 },
      { id: 'new', name: '新成员', role: 'product', prompt: '', version: 0 },
    ],
    messages: [
      { id: 'hello', role: 'assistant', status: 'succeeded', content: '你想讨论什么问题？', author_name: '主持人', agent_id: 'host' },
      { id: 'request', role: 'user', status: 'succeeded', content: '核对恢复规则', created_at: '2026-11-30T12:34:00Z' },
      { id: 'old-dev', role: 'assistant', status: 'succeeded', content: '旧回复', author_name: '研发', agent_id: 'dev' },
      { id: 'opinion', role: 'assistant', status: 'succeeded', content: '保留历史', author_name: '研发', agent_id: 'dev', target_user_name: '陈晨' },
      { id: 'followup', role: 'assistant', status: 'succeeded', content: '请核对客户端', author_name: '测试', agent_id: 'qa', target_agent_id: 'dev' },
    ],
    topic: { id: 't1', title: '归档会话', entries: [
      { id: 'note', kind: 'suggestion', content: '保留历史', agent_id: 'dev', source_ids: ['opinion'] },
    ] },
    latest_message_by_member: { dev: 'opinion', review: 'older-review' },
    rounds: [{ id: 'r1', status: 'succeeded', message_id: 'request', target_agent_id: 'dev' }],
    drafts: [{ id: 'draft-dev', content: '检查恢复入口', target_agent_id: 'dev' }],
  }
  const posts: Array<{ key: string | null; body: Record<string, unknown> }> = []
  const originalFetch = globalThis.fetch
  let listOptIn = false
  globalThis.fetch = async (input, init) => {
    const url = new URL(String(input), 'http://localhost')
    if (url.pathname === '/api/chat-sessions/quick-buttons') return Response.json({
      buttons: [{ id: 'scope', label: '补充验收范围', prompt: '请补充验收范围。' }],
    })
    if (url.pathname.startsWith('/api/project-actions/')) return Response.json({ runs: [], active_action_ids: [] })
    if (url.pathname === '/api/chat-sessions') {
      listOptIn ||= url.searchParams.get('include_roundtable') === 'true'
      return Response.json({ sessions: [{ id: 'table-a', project_id: project.id, title: snapshot.title, kind: 'roundtable' }] })
    }
    if (url.pathname === '/api/chat-sessions/table-a/messages/older-review') return Response.json({
      id: 'older-review', role: 'assistant', status: 'succeeded', content: '较早的评审回复', author_name: '评审', author_id: 'review',
    })
    if (url.pathname === '/api/chat-sessions/table-a/roundtable') return Response.json(snapshot)
    if (url.pathname === '/api/chat-sessions/table-a/roundtable/messages') {
      const body = JSON.parse(String(init?.body))
      posts.push({ key: new Headers(init?.headers).get('Idempotency-Key'), body })
      if (body.draft_id) snapshot.drafts = snapshot.drafts.filter(draft => draft.id !== body.draft_id)
      return Response.json({ message_id: 'message-2', round_id: 'round-2' })
    }
    if (url.pathname === '/api/chat-sessions/table-a') assert.fail('An ordinary chat must not hydrate a roundtable')
    return Response.json({ providers: [], assistants: [] })
  }

  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const button = (label: string, within: ParentNode = container) => {
    const node = [...within.querySelectorAll<HTMLButtonElement>('button')].find(item =>
      item.textContent?.trim() === label || item.getAttribute('aria-label') === label)
    assert.ok(node, `${label}: ${container.textContent}`)
    return node
  }
  const enter = async (text: string) => {
    const textarea = container.querySelector('textarea')!
    await act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value')!.set!.call(textarea, text)
      textarea.dispatchEvent(new window.Event('input', { bubbles: true }))
    })
  }
  try {
    await act(async () => {
      root.render(<MemoryRouter initialEntries={['/chat?project=Roundtable%20project&session=table-a']}>
        <I18nProvider><ChatWorkspace /></I18nProvider>
      </MemoryRouter>)
    })
    for (let attempt = 0; !container.querySelector('.roundtable-seat') && attempt < 10; attempt++) {
      await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })
    }
    assert.equal(listOptIn, true)
    assert.equal(button('消息历史').getAttribute('aria-selected'), 'true')
    await act(async () => button('看板').click())
    assert.equal(container.querySelector('.roundtable-topic h2')?.textContent, '归档会话')
    const titleBar = container.querySelector('.conversation-title-actions')!
    for (const label of ['复制对话链接', '新建对话', '对话窗口', '查看归档', '打开目录', 'Git', '设置']) {
      assert.ok(button(label, titleBar))
    }
    await act(async () => button('新建对话', titleBar).click())
    const dialog = container.querySelector('[role="dialog"][aria-label="新建对话"]')!
    assert.ok(button('普通对话', dialog))
    assert.ok(button('圆桌会话', dialog))
    await act(async () => button('关闭', dialog).click())
    await act(async () => button('查看原文').click())
    assert.equal(button('消息历史').getAttribute('aria-selected'), 'true')
    assert.equal(container.querySelector('[data-message-id="opinion"] .roundtable-message-author')?.textContent, '研发')
    assert.equal(container.querySelector('[data-message-id="request"] .roundtable-message-mention')?.textContent, '@研发')
    assert.equal(container.querySelector('[data-message-id="opinion"] .roundtable-message-mention')?.textContent, '@我')
    assert.equal(container.querySelector('[data-message-id="followup"] .roundtable-message-mention')?.textContent, '@研发')
    const request = container.querySelector('[data-message-id="request"]')!
    assert.match(request.querySelector('header time')?.textContent ?? '', /^\d{2}:\d{2}$/)
    assert.equal(Boolean(request.querySelector('header .roundtable-message-mention')), false)
    assert.equal(request.querySelector('.roundtable-message-body .roundtable-message-mention')?.textContent, '@研发')
    assert.equal(Boolean(container.querySelector('[data-message-id="followup"].roundtable-message-dispatch')), true)
    assert.equal(Boolean(container.querySelector('[data-message-id="hello"]')), false)
    assert.equal(container.querySelectorAll('.chat-message-row').length, 0)
    assert.equal(container.textContent?.includes('主持人'), false)
    assert.ok(button('协调', container.querySelector('.roundtable-recipients')!))
    const aside = container.querySelector('.roundtable-history-aside')!
    assert.equal(aside.querySelector('.roundtable-seating-section h3')?.textContent, '成员')
    assert.equal(aside.querySelector('.roundtable-aside-board .roundtable-topic h2')?.textContent, '归档会话')
    assert.equal(container.querySelector('.roundtable-toolbar [aria-label="成员"]') !== null, false)
    assert.equal(Boolean(button('研发', aside).querySelector('.roundtable-role-avatar[data-role="engineering"] svg')), true)
    await act(async () => button('成员', container.querySelector('.roundtable-toolbar')!).click())
    assert.equal(aside.getAttribute('data-expanded'), 'true')
    await act(async () => button('新成员', aside).click())
    assert.equal(button('新成员', aside).getAttribute('aria-pressed'), 'true')
    assert.ok(button('新成员 · 设置', aside))
    await act(async () => button('评审', aside).click())
    assert.equal(document.activeElement?.getAttribute('data-message-id'), 'older-review')
    assert.equal(aside.getAttribute('data-expanded'), 'false')
    await act(async () => button('研发', aside).click())
    assert.equal(document.activeElement?.getAttribute('data-message-id'), 'opinion')
    assert.equal(button('协调', container.querySelector('.roundtable-recipients')!).getAttribute('aria-pressed'), 'true')
    await act(async () => button('补充验收范围').click())
    assert.equal(container.querySelector('textarea')?.value, '请补充验收范围。')
    await enter('开始协调')
    await act(async () => button('发送').click())
    assert.deepEqual(posts[0]?.body, { content: '开始协调', project_id: project.id })
    assert.ok(posts[0]?.key)
    await act(async () => button('研发', container.querySelector('.roundtable-recipients')!).click())
    await enter('复核也在此表')
    await act(async () => button('发送').click())
    assert.deepEqual(posts[1]?.body, { content: '复核也在此表', target_agent_id: 'dev', project_id: project.id })
    await act(async () => button('作为新轮发送').click())
    assert.deepEqual(posts[2], { key: 'draft-dev', body: { draft_id: 'draft-dev', project_id: project.id } })
    assert.equal(container.textContent?.includes('检查恢复入口'), false)
  } finally {
    await act(async () => root.unmount())
    globalThis.fetch = originalFetch
    await window.happyDOM.close()
  }
})
