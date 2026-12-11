import assert from 'node:assert/strict'
import test from 'node:test'
import { readFileSync } from 'node:fs'
import { useUserSettingsStore } from '../src/stores/userSettingsStore'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import MessageMetaBar from '../src/components/MessageMetaBar'
import { I18nProvider } from '../src/i18n'
import { installDomEnvironment } from './helpers/domEnv'
import { formatConversationDateTime } from '../src/utils/datetime'

test('timeline timestamp overrides do not change duration or the default timestamp for other conversations', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const started = '2026-12-08T16:36:39+08:00'
  const ended = '2026-12-08T16:45:01+08:00'
  try {
    for (const timestamp of [undefined, ended]) {
      await act(async () => root.render(<I18nProvider><MessageMetaBar
        startedAt={started} endedAt={ended} timestamp={timestamp} onViewPrompt={() => {}}
      /></I18nProvider>))
      const date = formatConversationDateTime(timestamp ?? started, Date.now(), 'zh-CN')
      assert.equal([...container.querySelectorAll('[title]')].some(element => element.getAttribute('title') === date), true)
      assert.equal(container.textContent.includes('8分22秒'), true)
    }
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('failed execution message shows a retry action beside its failure badge', async () => {
  const { window } = installDomEnvironment()
  const root = createRoot(window.document.body.appendChild(window.document.createElement('div')))
  let retried = 0
  try {
    await act(async () => root.render(
      <I18nProvider>
        <MessageMetaBar
          status="failed"
          messageId="failed-message"
          onViewPrompt={() => undefined}
          onRetryFailedMessage={() => { retried += 1 }}
        />
      </I18nProvider>,
    ))
    const retry = window.document.querySelector('button[title="重启失败的消息"]') as HTMLButtonElement | null
    assert.ok(retry)
    assert.equal(retry.textContent?.trim(), '重启')
    await act(async () => retry.click())
    assert.equal(retried, 1)
    await act(async () => root.render(
      <I18nProvider>
        <MessageMetaBar
          status="failed"
          messageId="failed-message"
          onViewPrompt={() => undefined}
          onRetryFailedMessage={() => { retried += 1 }}
          retryingFailedMessage
        />
      </I18nProvider>,
    ))
    assert.equal((window.document.querySelector('button[title="重启失败的消息"]') as HTMLButtonElement).disabled, true)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('retry action stays hidden for completed and read-only messages', async () => {
  const { window } = installDomEnvironment()
  const root = createRoot(window.document.body.appendChild(window.document.createElement('div')))
  try {
    await act(async () => root.render(
      <I18nProvider>
        <MessageMetaBar status="failed" onViewPrompt={() => undefined} />
      </I18nProvider>,
    ))
    assert.equal(window.document.querySelector('button[title="重启失败的消息"]'), null)
    await act(async () => root.render(
      <I18nProvider>
        <MessageMetaBar onViewPrompt={() => undefined} onRetryFailedMessage={() => undefined} />
      </I18nProvider>,
    ))
    assert.equal(window.document.querySelector('button[title="重启失败的消息"]'), null)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('manual review renders the green set-complete action beside its badge', async () => {
  const { window } = installDomEnvironment()
  const root = createRoot(window.document.body.appendChild(window.document.createElement('div')))
  let completed = 0
  try {
    await act(async () => root.render(
      <I18nProvider>
        <MessageMetaBar
          reviewMode
          reviewStatus="terminated"
          onViewPrompt={() => undefined}
          onSetReviewComplete={() => { completed += 1 }}
        />
      </I18nProvider>,
    ))
    const button = [...window.document.querySelectorAll('button')]
      .find((item) => item.textContent?.trim() === '完成步骤') as HTMLButtonElement | undefined
    assert.ok(button)
    assert.equal(button.style.color, 'var(--success)')
    await act(async () => button.click())
    assert.equal(completed, 1)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('stopped automatic review can show the same set-complete action', async () => {
  const { window } = installDomEnvironment()
  const root = createRoot(window.document.body.appendChild(window.document.createElement('div')))
  let completed = 0
  try {
    await act(async () => root.render(
      <I18nProvider>
        <MessageMetaBar
          status="cancelled"
          onViewPrompt={() => undefined}
          onSetReviewComplete={() => { completed += 1 }}
        />
      </I18nProvider>,
    ))
    const button = [...window.document.querySelectorAll('button')]
      .find((item) => item.textContent?.trim() === '完成步骤') as HTMLButtonElement | undefined
    assert.ok(button)
    const summary = button.closest('.process-trace-session-summary')
    assert.ok(summary)
    const rightMeta = summary.querySelector('.message-meta-details')
    assert.ok(rightMeta)
    assert.ok(button.parentElement === summary)
    assert.ok([...summary.children].indexOf(button) < [...summary.children].indexOf(rightMeta))
    await act(async () => button.click())
    assert.equal(completed, 1)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('failed execution can show restart and set-complete together', async () => {
  const { window } = installDomEnvironment()
  const root = createRoot(window.document.body.appendChild(window.document.createElement('div')))
  let retried = 0
  let completed = 0
  try {
    await act(async () => root.render(
      <I18nProvider>
        <MessageMetaBar
          status="failed"
          onViewPrompt={() => undefined}
          onRetryFailedMessage={() => { retried += 1 }}
          onSetReviewComplete={() => { completed += 1 }}
        />
      </I18nProvider>,
    ))
    const restart = window.document.querySelector('button[title="重启失败的消息"]') as HTMLButtonElement | null
    const complete = [...window.document.querySelectorAll('button')]
      .find((item) => item.textContent?.trim() === '完成步骤') as HTMLButtonElement | undefined
    assert.ok(restart)
    assert.ok(complete)
    await act(async () => restart.click())
    await act(async () => complete.click())
    assert.equal(retried, 1)
    assert.equal(completed, 1)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('stopped execution can show restart and set-complete together', async () => {
  const { window } = installDomEnvironment()
  const root = createRoot(window.document.body.appendChild(window.document.createElement('div')))
  let restarted = 0
  let completed = 0
  try {
    await act(async () => root.render(
      <I18nProvider>
        <MessageMetaBar
          status="stopped"
          onViewPrompt={() => undefined}
          onRestartStoppedMessage={() => { restarted += 1 }}
          onSetReviewComplete={() => { completed += 1 }}
        />
      </I18nProvider>,
    ))
    const restart = window.document.querySelector('button[title="用新会话重跑"]') as HTMLButtonElement | null
    const complete = [...window.document.querySelectorAll('button')]
      .find((item) => item.textContent?.trim() === '完成步骤') as HTMLButtonElement | undefined
    assert.ok(restart)
    assert.ok(complete)
    await act(async () => restart.click())
    await act(async () => complete.click())
    assert.equal(restarted, 1)
    assert.equal(completed, 1)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})


for (const width of [390, 1280]) {
  test(`running messages keep prompt inspection visible at ${width}px`, async () => {
    const { window } = installDomEnvironment()
    window.happyDOM.setWindowSize({ width })
    const document = window.document
    const style = document.createElement('style')
    style.textContent = readFileSync(new URL('../src/index.css', import.meta.url), 'utf8')
      + readFileSync(new URL('../src/mobile.css', import.meta.url), 'utf8')
    document.head.appendChild(style)
    const host = document.body.appendChild(document.createElement('div'))
    host.className = 'chat-message-row'
    host.setAttribute('data-thinking', 'true')
    const root = createRoot(host)
    const previous = useUserSettingsStore.getState().openMode
    useUserSettingsStore.setState({ openMode: true })
    let inspected = ''
    try {
      await act(async () => root.render(
        <I18nProvider>
          <MessageMetaBar running prompt="actual input" onViewPrompt={(value) => { inspected = value }} />
        </I18nProvider>,
      ))
      const button = document.querySelector<HTMLButtonElement>('.chat-message-action--prompt')!
      assert.ok(button)
      assert.notEqual(window.getComputedStyle(button).display, 'none')
      const visibleLabel = () => [...button.querySelectorAll('span')]
        .filter((item) => window.getComputedStyle(item).display !== 'none')
        .map((item) => item.textContent).join('')
      assert.equal(visibleLabel(), width <= 1023 ? '提示词' : '查看提示词')
      await act(async () => button.click())
      assert.equal(inspected, 'actual input')
      const copy = host.appendChild(document.createElement('button'))
      copy.className = 'chat-message-action'
      if (width <= 1023) assert.equal(window.getComputedStyle(copy).display, 'none')
    } finally {
      await act(async () => { useUserSettingsStore.setState({ openMode: previous }) })
      await act(async () => root.unmount())
      await window.happyDOM.close()
    }
  })
}
