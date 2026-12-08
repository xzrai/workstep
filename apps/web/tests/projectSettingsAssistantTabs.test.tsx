import { MemoryRouter } from 'react-router-dom'
// Must stay first: react-dom snapshots DOM support during module evaluation.
import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { chatSessionApi, projectApi, skillApi, type Project } from '../src/api/client'
import { projectAuditApi } from '../src/api/projectAudit'
import ProjectSettingsPanel from '../src/components/ProjectSettingsPanel'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import { useProjectStore } from '../src/stores/projectStore'
import { useChatListStore } from '../src/stores/chatSessionStore'

function setNativeValue(
  window: ReturnType<typeof installDomEnvironment>['window'],
  element: HTMLInputElement | HTMLTextAreaElement,
  value: string,
) {
  const prototype = element instanceof window.HTMLTextAreaElement
    ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype
  Object.getOwnPropertyDescriptor(prototype, 'value')!.set!.call(element, value)
}

const project: Project = {
  id: 'project-1',
  name: 'demo',
  path: '/tmp/demo',
  steps: [],
  workflows: [],
}

test('system prompt and reorderable quick buttons use separate settings tabs', async () => {
  const { window } = installDomEnvironment()
  const originalRename = projectApi.rename
  const projectState = useProjectStore.getState()
  useProjectStore.setState({ projects: [project], activeProject: project })
  const renames: string[] = []
  projectApi.rename = async (_path, name) => { renames.push(name); return { ...project, name } }
  const originalAudit = projectAuditApi.list
  projectAuditApi.list = async () => ({ items: [], next_before: null, retention_days: 30 })
  const originalSettings = projectApi.settings
  const originalSetConcurrency = projectApi.setConcurrency
  const originalSaveQuickButtons = chatSessionApi.saveQuickButtons
  const originalSaveProjectPrompts = chatSessionApi.saveProjectPrompts
  const originalListSkills = skillApi.list
  const concurrencySaves: Array<{ maxTasks: number | null; maxChats: number | null; scheduleExempt: boolean | null }> = []
  const quickButtonSaves: Array<Array<{ id: string; label: string; prompt: string }>> = []
  const skillListCalls: string[] = []
  const promptSaves: Array<{ prompt?: string; review_prompt?: string }> = []
  chatSessionApi.saveProjectPrompts = async (projectId, changes) => {
    assert.equal(projectId, project.id)
    promptSaves.push(JSON.parse(JSON.stringify(changes)))
    return changes
  }
  projectApi.settings = async () => ({
    name: project.name,
    path: project.path,
    chat_system_prompt: '你是助手',
    chat_review_prompt: '检查项目验收证据',
    quick_buttons: [
      { id: 'explain', label: '解释', prompt: '请解释' },
      { id: 'docs', label: '<a href="https://example.com">打开文档</a>', prompt: '' },
    ],
    concurrency: {
      global: { max_tasks: 0, max_chats: 0, schedule_exempt: false },
      project: { max_tasks: null, max_chats: null, schedule_exempt: null },
      effective: { max_tasks: 0, max_chats: 0, schedule_exempt: false },
    },
  })
  chatSessionApi.saveQuickButtons = async (_projectId, buttons) => {
    quickButtonSaves.push(buttons)
    return { buttons }
  }
  skillApi.list = async (projectId) => {
    skillListCalls.push(projectId)
    return {
      project_id: projectId,
      project_name: project.name,
      project_path: project.path,
      skills: [],
      compatible_engines: ['codex'],
      takes_effect: 'next_run',
    }
  }
  projectApi.setConcurrency = async (_projectId, config) => {
    concurrencySaves.push(config)
    return {
      saved: true,
      project: {
        max_tasks: config.maxTasks,
        max_chats: config.maxChats,
        schedule_exempt: config.scheduleExempt,
      },
    }
  }
  useChatListStore.setState({ quickButtons: [] })
  useLocaleStore.setState({ locale: 'zh-CN' })

  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => {
      root.render(
        <MemoryRouter><I18nProvider>
          <ProjectSettingsPanel project={project} onClose={() => {}} />
        </I18nProvider></MemoryRouter>,
      )
    })
    await act(async () => { await Promise.resolve() })

    const nameInput = container.querySelector<HTMLInputElement>('input')!
    await act(async () => {
      setNativeValue(window, nameInput, '新项目名')
      nameInput.dispatchEvent(new Event('input', { bubbles: true }))
    })
    const nameSave = [...container.querySelectorAll('button')].find(button => button.textContent?.trim() === '保存')!
    await act(async () => nameSave.click())
    assert.deepEqual(renames, ['新项目名'])
    assert.equal(useProjectStore.getState().projects[0].name, '新项目名')
    assert.equal(useProjectStore.getState().activeProject?.name, '新项目名')

    const auditNav = [...container.querySelectorAll('button')].find(button => button.textContent?.trim() === '操作审计')
    assert.ok(auditNav)
    await act(async () => auditNav.click())
    assert.ok(container.textContent?.includes('暂无远程操作记录'))

    const assistantNav = [...container.querySelectorAll('button')]
      .find((button) => button.textContent?.trim() === '对话助手')
    assert.ok(assistantNav)
    await act(async () => assistantNav.click())

    assert.ok(container.querySelector('[role="tablist"]') === null)
    assert.ok([...container.querySelectorAll('label')]
      .some((label) => label.textContent?.includes('全局提示词')))
    const reviewPrompt = container.querySelector<HTMLTextAreaElement>('#project-chat-review-prompt')!
    assert.equal(reviewPrompt.labels?.[0]?.textContent, '默认复核提示词')
    assert.equal(reviewPrompt.value, '检查项目验收证据')
    await act(async () => {
      setNativeValue(window, reviewPrompt, '核对实际结果')
      reviewPrompt.dispatchEvent(new Event('input', { bubbles: true }))
    })
    const promptSave = [...container.querySelectorAll('button')].find(button => button.textContent?.trim() === '保存')!
    await act(async () => promptSave.click())
    assert.deepEqual(promptSaves, [{ review_prompt: '核对实际结果' }])
    assert.equal(promptSave.disabled, true)

    const quickButtonsNav = [...container.querySelectorAll('button')]
      .find((button) => button.textContent?.trim() === '快捷按钮')
    assert.ok(quickButtonsNav)
    await act(async () => quickButtonsNav.click())

    const buttonList = container.querySelector('[data-testid="quick-button-list"]')
    assert.ok(buttonList)
    const draggableButtons = [...buttonList.querySelectorAll<HTMLButtonElement>('button[draggable="true"]')]
    assert.deepEqual(
      draggableButtons.map((button) => button.textContent?.trim()),
      ['解释', '<a href="https://example.com">打开文档</a>'],
    )
    assert.equal(
      draggableButtons[1].querySelector('.ws-marquee')?.textContent,
      '<a href="https://example.com">打开文档</a>',
    )

    await act(async () => {
      draggableButtons[1].dispatchEvent(new Event('dragstart', { bubbles: true }))
      draggableButtons[0].dispatchEvent(new Event('dragover', { bubbles: true, cancelable: true }))
      draggableButtons[0].dispatchEvent(new Event('drop', { bubbles: true, cancelable: true }))
    })

    assert.deepEqual(
      [...buttonList.querySelectorAll<HTMLButtonElement>('button[draggable="true"]')]
        .map((button) => button.textContent?.trim()),
      ['<a href="https://example.com">打开文档</a>', '解释'],
    )

    const save = [...container.querySelectorAll('button')]
      .find((button) => button.textContent?.trim() === '保存')
    assert.ok(save)
    await act(async () => save.click())

    assert.equal(quickButtonSaves[0][0].prompt, '')

    assert.deepEqual(
      useChatListStore.getState().quickButtons.map((button) => button.label),
      ['<a href="https://example.com">打开文档</a>', '解释'],
    )

    const addTab = [...buttonList.querySelectorAll('button')]
      .find((button) => button.textContent?.trim() === '添加快捷按钮')
    assert.ok(addTab)
    await act(async () => addTab.click())
    assert.equal(buttonList.querySelectorAll('button[draggable="true"]').length, 3)
    assert.equal(buttonList.querySelector('[aria-current="true"]')?.textContent?.trim(), '新快捷按钮')
    const typeSelect = container.querySelector<HTMLSelectElement>('[data-testid="quick-button-type"]')
    assert.ok(typeSelect)
    assert.equal(typeSelect.value, '')
    assert.ok(container.querySelector('[data-testid="quick-button-prompt"]') === null)

    const concurrencyNav = [...container.querySelectorAll<HTMLButtonElement>('button')]
      .find((button) => button.textContent?.trim() === '并发限制')
    assert.ok(concurrencyNav)
    await act(async () => concurrencyNav.click())

    const taskLimit = container.querySelector<HTMLInputElement>('#project-max-tasks')
    const chatLimit = container.querySelector<HTMLInputElement>('#project-max-chats')
    assert.equal(taskLimit?.value, '0')
    assert.equal(taskLimit?.getAttribute('aria-valuetext'), '不限制')
    assert.equal(chatLimit?.value, '0')
    assert.equal(taskLimit?.type, 'number')
    assert.ok(taskLimit?.list === null)
    await act(async () => {
      setNativeValue(window, taskLimit!, '')
      taskLimit!.dispatchEvent(new Event('input', { bubbles: true }))
    })
    assert.equal(taskLimit?.value, '')
    assert.equal([...container.querySelectorAll<HTMLButtonElement>('button')].find(button => button.textContent?.trim() === '保存')!.disabled, true)

    await act(async () => {
      setNativeValue(window, taskLimit!, '0')
      taskLimit!.dispatchEvent(new Event('input', { bubbles: true }))
      setNativeValue(window, chatLimit!, '2')
      chatLimit!.dispatchEvent(new Event('input', { bubbles: true }))
    })
    const concurrencySave = [...container.querySelectorAll<HTMLButtonElement>('button')]
      .find((button) => button.textContent?.trim() === '保存')
    assert.ok(concurrencySave)
    await act(async () => concurrencySave.click())
    assert.deepEqual(concurrencySaves, [{ maxTasks: 0, maxChats: 2, scheduleExempt: false }])

    const skillsNav = [...container.querySelectorAll<HTMLButtonElement>('button')]
      .find((button) => button.textContent?.trim() === '技能中心')
    assert.ok(skillsNav)
    await act(async () => skillsNav.click())
    await act(async () => { await Promise.resolve() })
    assert.deepEqual(skillListCalls, [project.id])
    assert.match(container.textContent || '', /选择当前项目允许使用的本地技能/)
  } finally {
    projectApi.rename = originalRename
    useProjectStore.setState(projectState, true)
    projectAuditApi.list = originalAudit
    projectApi.settings = originalSettings
    projectApi.setConcurrency = originalSetConcurrency
    chatSessionApi.saveQuickButtons = originalSaveQuickButtons
    chatSessionApi.saveProjectPrompts = originalSaveProjectPrompts
    skillApi.list = originalListSkills
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})
