import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { I18nProvider } from '../src/i18n'
import OnboardingChecklist from '../src/components/OnboardingChecklist'
import { resetOnboardingStoreForTests, useOnboardingStore } from '../src/stores/onboardingStore'
import { DEFAULT_ONBOARDING_STATE } from '../src/utils/onboarding'

const PROPS = {
  creatingWorkflow: false,
  error: '',
  onOpenProvider: () => {},
  onOpenLocalAgent: () => {},
  onOpenEngine: () => {},
  onOpenProject: () => {},
  onCreateWorkflow: () => {},
  onCreateTask: () => {},
}

async function renderChecklist(onCreateTask: () => void) {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  await act(async () => root.render(
    <I18nProvider><OnboardingChecklist {...PROPS} onCreateTask={onCreateTask} /></I18nProvider>,
  ))
  return { window, container, root }
}

function actionButton(container: HTMLElement) {
  const button = container.querySelector<HTMLElement>('.onboarding-step-list button')
  assert.ok(Boolean(button))
  return button!
}

test('opening the task panel does not finish the checklist before a task exists', async () => {
  resetOnboardingStoreForTests()
  const onboarding = useOnboardingStore.getState()
  onboarding.start()
  onboarding.recordProvider('provider-1')
  onboarding.recordEngine('pydantic_ai')
  onboarding.recordProject('project-1')
  onboarding.recordWorkflow('workflow-1')
  let created = 0
  const { window, container, root } = await renderChecklist(() => { created++ })
  try {
    assert.equal(useOnboardingStore.getState().currentStep, 'task')
    await act(async () => actionButton(container).click())
    assert.equal(created, 1)
    // 任务还没建出来，清单必须仍是进行中，taskId 也保持为空
    const state = useOnboardingStore.getState()
    assert.equal(state.status, 'active')
    assert.equal(state.taskId, null)
    assert.equal(state.completedSteps.length, 4)
  } finally {
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('cancelling the project picker keeps the project step open', async () => {
  resetOnboardingStoreForTests()
  const onboarding = useOnboardingStore.getState()
  onboarding.start()
  onboarding.recordProvider('provider-1')
  onboarding.recordEngine('pydantic_ai')
  const { window, container, root } = await renderChecklist(() => {})
  try {
    assert.equal(useOnboardingStore.getState().currentStep, 'project')
    await act(async () => actionButton(container).click())
    const state = useOnboardingStore.getState()
    assert.equal(state.status, 'active')
    assert.equal(state.projectId, null)
    assert.equal(state.completedSteps.length, 2)
  } finally {
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('provider and engine steps still advance when their settings open', async () => {
  resetOnboardingStoreForTests()
  useOnboardingStore.getState().start()
  const { window, container, root } = await renderChecklist(() => {})
  try {
    await act(async () => actionButton(container).click())
    assert.equal(useOnboardingStore.getState().currentStep, 'engine')
    await act(async () => actionButton(container).click())
    assert.equal(useOnboardingStore.getState().currentStep, 'project')
  } finally {
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('the default dismissed state renders nothing', async () => {
  resetOnboardingStoreForTests()
  useOnboardingStore.setState({ ...DEFAULT_ONBOARDING_STATE })
  const { window, container, root } = await renderChecklist(() => {})
  try {
    assert.equal(Boolean(container.querySelector('.onboarding-checklist')), false)
  } finally {
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})