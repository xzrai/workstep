import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'

const source = await readFile(new URL('../src/components/ChatInput.tsx', import.meta.url), 'utf8')
const assistantPanel = await readFile(new URL('../src/components/AssistantChatPanel.tsx', import.meta.url), 'utf8')
const taskDetail = await readFile(new URL('../src/components/TaskDetailView.tsx', import.meta.url), 'utf8')
const taskDetailHeader = await readFile(new URL('../src/components/TaskDetailHeader.tsx', import.meta.url), 'utf8')
const taskDetailPage = await readFile(new URL('../src/pages/TaskDetail.tsx', import.meta.url), 'utf8')
const taskShareButton = await readFile(new URL('../src/components/TaskShareButton.tsx', import.meta.url), 'utf8')
const chatPage = await readFile(new URL('../src/pages/ChatPage.tsx', import.meta.url), 'utf8')
const css = await readFile(new URL('../src/index.css', import.meta.url), 'utf8')
const mobileCss = await readFile(new URL('../src/mobile.css', import.meta.url), 'utf8')

test('shared chat input stays centered and leaves room on wide conversations', () => {
  assert.match(source, /className="chat-input-root"/)
  assert.match(css, /\.chat-input-root,\s*\.chat-quick-prompts\s*\{[^}]*width:\s*100%/s)
})

test('mobile chat input keeps the engine quota visible in the scrollable toolbar', () => {
  assert.match(mobileCss, /\.chat-input-quota-refresh\s*\{[^}]*min-height:\s*0/s)
  assert.doesNotMatch(mobileCss, /\.chat-input-quota\s*\{[^}]*display:\s*none/s)
})

test('chat input toolbar wraps controls instead of overflowing narrow composers', () => {
  assert.match(source, /className="chat-input-toolbar"/)
  assert.match(css, /\.chat-input-toolbar\s*\{[^}]*flex-wrap:\s*wrap/s)
})

test('task detail places the optional reset-step control in the shared composer', () => {
  assert.match(source, /resetStep\?: ChatInputResetStep/)
  assert.match(source, /data-reset-step/)
  assert.ok(source.indexOf('data-reset-step') > source.indexOf('className="chat-input-attach"'))
  assert.match(taskDetail, /resetStep=\{can\('task\.restart'\) && \(resumableTarget \|\| chatTarget === 'coordinator'\)/)
  assert.match(taskDetailPage, /resumeStepWithMessage\([\s\S]*resetSession/)
  assert.match(taskDetailPage, /resetSession:\s*resetStep/)
})

test('mobile chat input controls scroll only within the space before the send button', () => {
  assert.match(source, /className="chat-input-toolbar-scroll"/)
  assert.match(mobileCss, /\.chat-input-toolbar-scroll\s*\{[^}]*flex:\s*1 1 auto[^}]*min-width:\s*0[^}]*overflow-x:\s*auto/s)
  assert.match(mobileCss, /\.chat-input-toolbar\s*\{[^}]*overflow:\s*hidden/s)
  assert.match(mobileCss, /--mobile-control-send:\s*calc\(var\(--mobile-control-composer\) \* 1\.375\)/)
  assert.match(mobileCss, /\.chat-input-send\s*\{[^}]*position:\s*absolute[^}]*width:\s*var\(--mobile-control-send\)[^}]*height:\s*var\(--mobile-control-send\)/s)
  assert.match(mobileCss, /\.chat-input-toolbar\s*\{[^}]*padding-right:\s*calc\(var\(--mobile-control-send\) \+ var\(--mobile-control-gap\)\)/s)
  assert.match(mobileCss, /\.chat-input-send > svg\s*\{[^}]*width:\s*calc\(13px \* 1\.375\)[^}]*height:\s*calc\(13px \* 1\.375\)/s)
  assert.doesNotMatch(mobileCss, /\.chat-input-send\s*\{[^}]*position:\s*sticky/s)
})
test('mobile task header keeps a plain compact id and moves bot and share to navigation', () => {
  assert.match(taskDetailPage, /navigationActions=\{[\s\S]*<TaskDiscussionGroups/)
  assert.match(taskDetailPage, /<TaskShareButton taskId=\{task\.id\}/)
  assert.match(taskShareButton, /className="task-detail-share-button"/)
  assert.match(taskDetailPage, /className="task-detail-id-button"/)
  assert.match(taskShareButton, /className="task-detail-share-label"/)
  assert.match(taskDetailPage, /className="task-detail-id-text"/)
  assert.match(taskDetailPage, /await copyMessageText\(task\.id\)/)
  assert.match(taskDetail, /actions=\{compact\s*\?\s*<>\{schedulesControl\}\{navigationActions\}\{debugWorkflowTools\}<\/>\s*:\s*debugWorkflowTools\}/)
  assert.match(mobileCss, /\.task-detail-discussion-button,\s*\.task-detail-share-button\s*\{[^}]*height:\s*var\(--mobile-control-regular\)/s)
  assert.match(mobileCss, /\.task-detail-id-button\s*\{[^}]*height:\s*var\(--task-detail-badge-height\)[^}]*border:\s*0[^}]*background:\s*transparent/s)
  assert.match(mobileCss, /\.task-detail-share-label\s*\{[^}]*display:\s*none/s)
  assert.match(mobileCss, /\.task-detail-id-button\s*\{[^}]*width:\s*84px[^}]*max-width:\s*84px/s)
  assert.doesNotMatch(mobileCss, /task-detail-id-scroll|task-detail-id-marquee/)
  assert.match(css, /\.task-detail-id-text\s*\{[^}]*text-overflow:\s*ellipsis/s)
  assert.match(taskDetailHeader, /className="task-detail-header-meta"/)
  assert.match(taskDetailHeader, /task\.created_at/)
  assert.match(taskDetailHeader, /task\.creator_name\s*\?\s*`\$\{t\('taskDetail\.creator'\)\}/)
  assert.match(taskDetailHeader, /className="task-detail-header-primary"/)
  assert.match(taskDetailHeader, /className="task-detail-header-secondary"/)
  assert.match(taskDetailHeader, /className="task-detail-header-actions"/)
  assert.match(mobileCss, /\.task-detail-header-fields\s*\{[^}]*display:\s*flex[^}]*flex-direction:\s*column/s)
  assert.match(mobileCss, /\.task-detail-header-primary,\s*\.task-detail-header-secondary\s*\{[^}]*display:\s*flex/s)
  assert.match(mobileCss, /\.task-detail-header-meta\s*\{[^}]*min-width:\s*0/s)
})

test('shared chat input composes unified engine quota across every composer', async () => {
  const usageSource = await readFile(new URL('../src/components/ChatInputUsage.tsx', import.meta.url), 'utf8')
  assert.match(source, /<ChatInputUsage[\s\S]*managed=\{quota === undefined/)
  assert.match(usageSource, /useEngineQuota\(projectId, selectedEngine, conversationKey, quotaFetchEnabled,\s*\{ engineId: selectedEngine, providerId: selectedProvider, all: showAll \}\)/)
  assert.match(usageSource, /<EngineQuotaPopover/)
  assert.match(assistantPanel, /onRefreshQuota=\{onRefreshQuota\}/)
})

test('quota popover is compact and its tabs follow the design-spec underline tab style', () => {
  const rule = (selector) => css.match(new RegExp(`${selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\s*\\{([^}]*)\\}`, 's'))?.[1] ?? ''
  const panel = rule('.engine-quota-panel')
  assert.match(panel, /width:\s*min\(320px,/)
  assert.match(panel, /max-height:\s*min\(420px,/)
  assert.match(panel, /font-size:\s*var\(--text-caption\)/)
  const tabs = rule('.engine-quota-tabs')
  assert.match(tabs, /border-bottom:\s*1px solid var\(--border-soft\)/)
  assert.doesNotMatch(tabs, /background:\s*var\(--border-soft\)/)
  const tab = rule('.engine-quota-tabs > [role="tab"]')
  assert.match(tab, /height:\s*var\(--space-5\)/)
  assert.match(tab, /font-size:\s*var\(--text-caption\)/)
  assert.match(rule('.chat-input-quota-heading > strong'), /font-size:\s*var\(--text-caption\)/)
  assert.match(tab, /color:\s*var\(--text-muted\)/)
  assert.match(tab, /border-radius:\s*0/)
  const selected = rule('.engine-quota-tabs > [role="tab"][aria-selected="true"]')
  assert.match(selected, /color:\s*var\(--accent\)/)
  assert.match(selected, /box-shadow:\s*inset 0 -2px var\(--accent\)/)
  assert.doesNotMatch(css, /\.engine-quota-filters/)
})
