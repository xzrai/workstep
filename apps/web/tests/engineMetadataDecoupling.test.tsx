import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import {
  chatSessionApi,
  engineApi,
  type EngineConfigField,
  type EngineConfigPayload,
  type EngineInfo,
} from '../src/api/client'
import EngineAvatar from '../src/components/EngineAvatar'
import EngineConfigForm from '../src/components/EngineConfigForm'
import EngineQuotaPopover from '../src/components/EngineQuotaPopover'
import EngineSettingsPanel from '../src/components/EngineSettingsPanel'
import { formatTokenUsage } from '../src/components/MessageResponseFooter'
import StepConfigFields from '../src/components/StepConfigFields'
import {
  engineColor,
  engineDescription,
  engineIcon,
  engineLabel,
  engineSupportsGoalMode,
  engineUsageCacheInputIncluded,
  isBuiltInEngine,
  publishEngineMetadata,
  resetEngineMetadataForTests,
  sortExecutionEngines,
} from '../src/engineMeta'
import { useChatSessionActions } from '../src/hooks/useChatSessionActions'
import { I18nProvider, useLocaleStore, zhCNT } from '../src/i18n'
import {
  resetEngineAvailabilityStoreForTests,
  toCoordinatorEngines,
} from '../src/stores/engineAvailabilityStore'
import { nativePermissionMenu, permissionSelection, type PermissionConfigOption } from '../src/utils/enginePermissions'
import { permissionFieldName, visiblePermissionFields } from '../src/utils/permissionLabels'
import { engineConfigOptionDescription, engineConfigOptionLabel } from '../src/utils/thinkingEffort'

test('unknown engine metadata drives icon, color, ordering, built-in flag, goal mode and usage cache semantics', () => {
  resetEngineMetadataForTests()
  try {
    publishEngineMetadata([{
      id: 'acme_agent',
      name: 'Acme Agent',
      description: 'Declarative zero-hardcode engine',
      icon: 'cursor',
      color: '#123456',
      display_order: -1,
      built_in: true,
      supports_goal_mode: true,
      usage_cache_input_included: false,
    }])

    assert.equal(engineLabel('acme_agent', zhCNT), 'Acme Agent')
    assert.equal(engineDescription('acme_agent', zhCNT), 'Declarative zero-hardcode engine')
    assert.equal(engineIcon('acme_agent'), 'cursor')
    assert.equal(engineColor('acme_agent'), '#123456')
    assert.equal(isBuiltInEngine('acme_agent'), true)
    assert.equal(isBuiltInEngine({ id: 'acme_external', built_in: false }), false)
    assert.equal(engineSupportsGoalMode('acme_agent'), true)
    assert.equal(engineSupportsGoalMode({ id: 'acme_no_goal', supports_goal_mode: false }), false)
    assert.equal(engineUsageCacheInputIncluded('acme_agent'), false)
    assert.equal(engineUsageCacheInputIncluded('acme_other'), true)

    const sorted = sortExecutionEngines([
      { id: 'pydantic_ai', installed: true },
      { id: 'acme_agent', installed: true },
      { id: 'acme_second', installed: true, display_order: 0.5 },
    ])
    assert.deepEqual(sorted.map((item) => item.id), ['acme_agent', 'pydantic_ai', 'acme_second'])

    const coordinatorList = toCoordinatorEngines([{
      id: 'acme_agent',
      name: 'Acme Agent',
      icon: 'cursor',
      color: '#123456',
      display_order: -1,
      usage_cache_input_included: false,
      supports_goal_mode: true,
      installed: true,
      configured: true,
      verified: true,
      built_in: true,
      mode: 'sdk',
      supports_coordinator: false,
      supports_session_fork: false,
      supports_provider: false,
      provider_protocols: [],
    } as EngineInfo])
    assert.equal(coordinatorList.length, 1)
    assert.equal(coordinatorList[0].id, 'acme_agent')
    assert.equal(coordinatorList[0].supports_goal_mode, true)
    assert.equal(coordinatorList[0].icon, 'cursor')
    assert.equal(coordinatorList[0].usage_cache_input_included, false)
  } finally {
    resetEngineMetadataForTests()
  }
})

test('EngineAvatar renders brand assets from icon prop or published metadata for unknown engines', async () => {
  const { window } = installDomEnvironment()
  resetEngineMetadataForTests()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    publishEngineMetadata([{ id: 'acme_cached_icon', icon: 'pydantic_ai' }])
    await act(async () => root.render(
      <div>
        <div data-case="prop"><EngineAvatar id="acme_prop_icon" icon="cursor" mode="cli" /></div>
        <div data-case="cached"><EngineAvatar id="acme_cached_icon" mode="agent" /></div>
        <div data-case="fallback"><EngineAvatar id="acme_no_icon" /></div>
      </div>,
    ))
    const propImg = container.querySelector<HTMLImageElement>('[data-case="prop"] img')
    assert.match(propImg?.src ?? '', /\/engine-icons\/cursor\.png$/)
    assert.equal(container.querySelector('[data-case="prop"] .engine-settings-icon-mode')?.textContent, 'CLI')

    const cachedImg = container.querySelector<HTMLImageElement>('[data-case="cached"] img')
    assert.match(cachedImg?.src ?? '', /\/engine-icons\/pydantic-ai\.svg$/)
    assert.equal(container.querySelector('[data-case="cached"] .engine-settings-icon-mode') === null, true)

    assert.equal(container.querySelector('[data-case="fallback"] img') === null, true)
    assert.equal(container.querySelector('[data-case="fallback"] svg') !== null, true)
  } finally {
    resetEngineMetadataForTests()
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('declarative permission metadata drives chat menu, settings form and step config for unknown engines', async () => {
  const { window } = installDomEnvironment()
  const previousLocale = useLocaleStore.getState().locale
  useLocaleStore.getState().setLocale('zh-CN')
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)

  const permissionOption: PermissionConfigOption = {
    id: 'guard_mode',
    name: 'Guard Mode',
    label_key: 'approval',
    show_native_value: true,
    chat_menu_hidden_values: ['plan'],
    type: 'select',
    currentValue: 'safe',
    options: [
      { value: 'safe', name: 'Safe', label_key: 'standard', native_label: 'safe / default' },
      { value: 'plan', name: 'Plan', label_key: 'plan' },
      { value: 'yolo', name: 'YOLO', label_key: 'bypass' },
    ],
  }

  const schemaFields: EngineConfigField[] = [
    {
      key: 'legacy_box',
      label: 'Legacy Box',
      type: 'select',
      placeholder: '',
      options: [{ value: 'a', label: 'A' }],
      required: false,
      help: '',
      default: '',
      sensitive: false,
      confirm_values: [],
      settings_hidden: true,
    },
    {
      key: 'guard_mode',
      label: '权限模式',
      label_key: 'approval',
      category: 'mode',
      show_native_value: true,
      settings_hidden_values: ['plan', 'legacy'],
      type: 'select',
      placeholder: '',
      options: [
        { value: 'safe', label: 'Safe', label_key: 'standard', native_label: 'safe / default' },
        { value: 'plan', label: 'Plan', label_key: 'plan' },
        { value: 'legacy', label: 'Legacy' },
        { value: 'yolo', label: 'YOLO', label_key: 'bypass' },
      ],
      required: false,
      help: '',
      default: 'safe',
      sensitive: false,
      confirm_values: ['yolo'],
    },
  ]

  try {
    assert.equal(permissionFieldName('acme_agent', permissionOption, zhCNT), '审批')

    const menu = nativePermissionMenu('acme_agent', [permissionOption], '', '跟随引擎', null, zhCNT)
    assert.equal(menu.title, '审批')
    assert.deepEqual(menu.options.slice(1).map((item) => item.label), ['标准审批', '全权限（免审批）'])
    assert.equal(menu.options[1].description, 'safe / default · 敏感操作前询问')
    assert.equal(menu.options[2].description, 'yolo · 跳过工具审批')
    assert.deepEqual(permissionSelection('acme_agent', menu.options[2].value), { guard_mode: 'yolo' })

    const visible = visiblePermissionFields('acme_agent', schemaFields)
    assert.deepEqual(visible.map((field) => field.key), ['guard_mode'])
    assert.deepEqual(visible[0].options?.map((opt) => opt.value), ['safe', 'yolo'])
    assert.equal(engineConfigOptionLabel(visible[0], visible[0].options![0], zhCNT, 'acme_agent'), '标准审批')
    assert.equal(
      engineConfigOptionDescription(visible[0], visible[0].options![0], zhCNT, 'acme_agent'),
      'safe / default · 敏感操作前询问',
    )

    const config: EngineConfigPayload = {
      fields: schemaFields,
      step_fields: schemaFields,
      values: { guard_mode: 'safe' },
      secrets: {},
    }
    await act(async () => root.render(
      <I18nProvider>
        <div data-case="settings"><EngineConfigForm engineId="acme_agent" config={config} /></div>
        <div data-case="step"><StepConfigFields engineId="acme_agent" fields={schemaFields} values={{}} onChange={() => {}} /></div>
      </I18nProvider>,
    ))

    const settingsOptions = [...container.querySelectorAll<HTMLOptionElement>('[data-case="settings"] select option')]
      .filter((option) => option.value)
    assert.deepEqual(settingsOptions.map((option) => option.value), ['safe', 'yolo'])
    assert.deepEqual(settingsOptions.map((option) => option.textContent), ['标准审批', '全权限（免审批）'])
    assert.equal(settingsOptions[0].getAttribute('data-description'), 'safe / default · 敏感操作前询问')
    assert.equal(container.querySelector('[data-case="settings"] #engine-config-acme_agent-legacy_box') === null, true)

    const stepOptions = [...container.querySelectorAll<HTMLOptionElement>('[data-case="step"] select option')]
      .filter((option) => option.value)
    assert.deepEqual(stepOptions.map((option) => option.value), ['safe', 'yolo'])
    assert.equal(stepOptions[1].textContent, '全权限（免审批）')
    assert.equal(stepOptions[1].getAttribute('data-description'), 'yolo · 跳过工具审批')
  } finally {
    useLocaleStore.getState().setLocale(previousLocale)
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('MessageResponseFooter computes cache hit rate from published engine metadata for unknown engines', () => {
  resetEngineMetadataForTests()
  try {
    publishEngineMetadata([
      { id: 'acme_claude_like', usage_cache_input_included: false },
      { id: 'acme_openai_like', usage_cache_input_included: true },
    ])
    const usage = {
      input_tokens: 100,
      output_tokens: 50,
      cache_read_input_tokens: 100,
      cache_creation_input_tokens: 0,
    }
    const claudeLikeSummary = formatTokenUsage(usage, zhCNT, 'zh-CN', 'acme_claude_like')
    const openaiLikeSummary = formatTokenUsage(usage, zhCNT, 'zh-CN', 'acme_openai_like')
    assert.match(claudeLikeSummary, /50\.0%/)
    assert.match(openaiLikeSummary, /100\.0%/)
  } finally {
    resetEngineMetadataForTests()
  }
})

test('EngineSettingsPanel uses built_in and icon metadata without engine ID hardcoding', async () => {
  const { window } = installDomEnvironment()
  const previousLocale = useLocaleStore.getState().locale
  useLocaleStore.getState().setLocale('zh-CN')
  resetEngineMetadataForTests()
  resetEngineAvailabilityStoreForTests()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originals = { list: engineApi.list, executionConfig: engineApi.executionConfig, models: engineApi.models }
  engineApi.list = async () => ({
    engines: [
      {
        id: 'acme_builtin',
        name: 'Acme Builtin',
        icon: 'tau',
        built_in: true,
        installed: true,
        configured: true,
        verified: true,
        enabled: true,
        display_order: 0,
        config: null,
      },
      {
        id: 'acme_cli',
        name: 'Acme CLI',
        icon: 'deepseek',
        built_in: false,
        installed: false,
        configured: false,
        verified: false,
        enabled: true,
        display_order: 1,
        config: null,
      },
    ] as EngineInfo[],
  })
  engineApi.executionConfig = async () => ({ engine: 'acme_builtin', resolved_engine: 'acme_builtin' })
  engineApi.models = async (id) => ({ engine_id: id, models: [], default_model: '', error: null })
  try {
    await act(async () => root.render(
      <I18nProvider>
        <EngineSettingsPanel hidden={false} refreshRevision={0} preferredProviderProtocol="" />
      </I18nProvider>,
    ))

    const builtinCard = container.querySelector('[data-engine-id="acme_builtin"]')!
    const cliCard = container.querySelector('[data-engine-id="acme_cli"]')!
    assert.match(builtinCard.querySelector<HTMLImageElement>('.engine-settings-icon img')?.src ?? '', /\/engine-icons\/tau\.png$/)
    assert.match(cliCard.querySelector<HTMLImageElement>('.engine-settings-icon img')?.src ?? '', /\/engine-icons\/deepseek\.png$/)

    await act(async () => {
      builtinCard.querySelector<HTMLButtonElement>('.engine-settings-config-button')!.click()
      await Promise.resolve()
    })
    let dialogButtons = [...document.querySelectorAll('.engine-config-dialog button')].map((button) => button.textContent?.trim())
    assert.equal(dialogButtons.includes(zhCNT('settings.editPath')), false)
    await act(async () => {
      document.querySelector<HTMLButtonElement>('.engine-config-dialog-close')!.click()
      await Promise.resolve()
    })
    await act(async () => {
      cliCard.querySelector<HTMLButtonElement>('.engine-settings-config-button')!.click()
      await Promise.resolve()
    })
    dialogButtons = [...document.querySelectorAll('.engine-config-dialog button')].map((button) => button.textContent?.trim())
    assert.equal(dialogButtons.includes(zhCNT('settings.editPath')), true)
  } finally {
    Object.assign(engineApi, originals)
    resetEngineMetadataForTests()
    resetEngineAvailabilityStoreForTests()
    useLocaleStore.getState().setLocale(previousLocale)
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('EngineQuotaPopover formats numeric credit balances uniformly for any engine', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(
      <I18nProvider>
        <EngineQuotaPopover
          inline
          selectedEngine="acme_agent"
          entries={[{
            engine_id: 'acme_agent',
            supported: true,
            status: 'ok',
            quota: { engine_id: 'acme_agent', credits: { balance: '123.4567', unlimited: false } },
          }]}
        />
      </I18nProvider>,
    ))
    assert.match(container.querySelector('.engine-quota-balance')?.textContent ?? '', /123\.46/)

    await act(async () => root.render(
      <I18nProvider>
        <EngineQuotaPopover
          inline
          selectedEngine="acme_agent"
          entries={[{
            engine_id: 'acme_agent',
            supported: true,
            status: 'ok',
            quota: { engine_id: 'acme_agent', credits: { balance: '$42', unlimited: false } },
          }]}
        />
      </I18nProvider>,
    ))
    assert.match(container.querySelector('.engine-quota-balance')?.textContent ?? '', /\$42/)
  } finally {
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('useChatSessionActions sends goal_mode based on published engine supports_goal_mode metadata', async () => {
  const { window } = installDomEnvironment()
  resetEngineMetadataForTests()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originalChat = chatSessionApi.chat
  const originalList = chatSessionApi.list
  const captured: Array<{ engine: string; goal_mode: boolean | undefined }> = []
  let activeEngine = 'acme_goal'
  chatSessionApi.chat = async (_sessionId, _projectId, _content, _key, overrides) => {
    captured.push({ engine: activeEngine, goal_mode: overrides?.goal_mode })
    return {
      turn_id: 'turn-1',
      session_id: 'sess-1',
      assistant_message_id: 'msg-1',
      status: 'running',
    }
  }
  chatSessionApi.list = async () => ({ sessions: [] })

  let actions!: ReturnType<typeof useChatSessionActions>
  function Harness({ engine }: { engine: string }) {
    actions = useChatSessionActions({
      sessionId: 'sess-1',
      projectId: 'proj-1',
      running: false,
      engineConfig: { engine, model: '', fastModel: '', visionModel: '', thinkingEffort: '', providerId: '' },
      permissionMode: '',
      planMode: false,
      goalMode: true,
      effectiveEngine: engine,
      onSessionIdChange: () => {},
      onTitleChange: () => {},
    })
    return null
  }

  try {
    publishEngineMetadata([
      { id: 'acme_goal', supports_goal_mode: true },
      { id: 'acme_plain', supports_goal_mode: false },
    ])
    activeEngine = 'acme_goal'
    await act(async () => root.render(<I18nProvider><Harness engine="acme_goal" /></I18nProvider>))
    await act(async () => { await actions.sendMessageNow('achieve goal') })

    activeEngine = 'acme_plain'
    await act(async () => root.render(<I18nProvider><Harness engine="acme_plain" /></I18nProvider>))
    await act(async () => { await actions.sendMessageNow('plain chat') })

    assert.deepEqual(captured, [
      { engine: 'acme_goal', goal_mode: true },
      { engine: 'acme_plain', goal_mode: undefined },
    ])
  } finally {
    chatSessionApi.chat = originalChat
    chatSessionApi.list = originalList
    resetEngineMetadataForTests()
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})
