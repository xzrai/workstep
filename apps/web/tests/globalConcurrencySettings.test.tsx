// Must stay first: react-dom snapshots DOM support during module evaluation.
import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { assistantApi } from '../src/api/client'
import GlobalConcurrencySettings from '../src/pages/GlobalConcurrencySettings'
import { I18nProvider, useLocaleStore } from '../src/i18n'

function setNativeValue(
  window: ReturnType<typeof installDomEnvironment>['window'],
  element: HTMLInputElement,
  value: string,
) {
  Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')!.set!.call(element, value)
}

test('global concurrency settings load and save task and chat limits', async () => {
  const { window } = installDomEnvironment()
  const originalGet = assistantApi.concurrencyConfig
  const originalSet = assistantApi.setConcurrencyConfig
  const saved: Array<{ max_tasks: number; max_chats: number; schedule_exempt: boolean }> = []
  assistantApi.concurrencyConfig = async () => ({
    saved: true,
    max_tasks: 3,
    max_chats: 5,
    schedule_exempt: false,
    task_retry_interval_minutes: 12,
  })
  assistantApi.setConcurrencyConfig = async (config) => {
    saved.push(config)
    return { saved: true, ...config }
  }
  useLocaleStore.setState({ locale: 'zh-CN' })

  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => {
      root.render(
        <I18nProvider>
          <GlobalConcurrencySettings />
        </I18nProvider>,
      )
    })
    await act(async () => { await Promise.resolve() })

    const taskInput = container.querySelector<HTMLInputElement>('#global-max-tasks')
    const chatInput = container.querySelector<HTMLInputElement>('#global-max-chats')
    const exemptInput = container.querySelector<HTMLInputElement>('#global-schedule-exempt')
    const retryInput = container.querySelector<HTMLInputElement>('#global-task-retry-interval')
    assert.equal(retryInput?.value, '12')
    assert.equal(taskInput?.value, '3')
    assert.equal(chatInput?.value, '5')
    assert.equal(taskInput?.type, 'number')
    assert.equal(taskInput?.inputMode, 'numeric')
    assert.equal(taskInput?.min, '0')
    assert.equal(taskInput?.step, '1')
    assert.ok(taskInput?.list === null)
    assert.equal(exemptInput?.checked, false)
    const autoResume = container.querySelector<HTMLInputElement>('#global-chat-auto-resume')!
    assert.equal(autoResume.checked, false)

    await act(async () => {
      setNativeValue(window, taskInput!, '2')
      taskInput!.dispatchEvent(new Event('input', { bubbles: true }))
      setNativeValue(window, chatInput!, '4')
      chatInput!.dispatchEvent(new Event('input', { bubbles: true }))
      exemptInput!.click()
      autoResume.click()
      setNativeValue(window, retryInput!, '0')
      retryInput!.dispatchEvent(new Event('input', { bubbles: true }))
    })
    const saveButton = [...container.querySelectorAll<HTMLButtonElement>('button')]
      .find((button) => button.textContent?.trim() === '保存')
    assert.ok(saveButton)
    await act(async () => saveButton.click())

    assert.deepEqual(saved, [{ max_tasks: 2, max_chats: 4, schedule_exempt: true, task_retry_interval_minutes: 0, auto_resume_interrupted_chats: true }])
    assert.match(container.textContent || '', /已保存/)
    for (const value of ['', '-1', '1.5', '10081']) {
      await act(async () => {
        setNativeValue(window, retryInput!, value)
        retryInput!.dispatchEvent(new Event('input', { bubbles: true }))
      })
      assert.equal(saveButton.disabled, true)
    }
    await act(async () => {
      setNativeValue(window, retryInput!, '5')
      retryInput!.dispatchEvent(new Event('input', { bubbles: true }))
    })
    assert.equal(saveButton.disabled, false)

    await act(async () => {
      setNativeValue(window, taskInput!, 'abc')
      taskInput!.dispatchEvent(new Event('input', { bubbles: true }))
    })
    assert.equal(taskInput?.value, '')
    assert.equal(saveButton.disabled, true)

    await act(async () => {
      setNativeValue(window, taskInput!, '')
      taskInput!.dispatchEvent(new Event('input', { bubbles: true }))
    })
    assert.equal(taskInput?.value, '')
    assert.equal(saveButton.disabled, true)
    await act(async () => saveButton.click())
    assert.equal(saved.length, 1)

    await act(async () => {
      setNativeValue(window, taskInput!, '0')
      taskInput!.dispatchEvent(new Event('input', { bubbles: true }))
    })
    assert.equal(taskInput?.value, '0')
    assert.equal(taskInput?.getAttribute('aria-valuetext'), '不限制')
    assert.equal(saveButton.disabled, false)
  } finally {
    assistantApi.concurrencyConfig = originalGet
    assistantApi.setConcurrencyConfig = originalSet
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})
