import { zhCNT, type TFunction } from '../i18n'

export const ONBOARDING_STORAGE_KEY = 'workstep:onboarding:v1'

export type OnboardingStep = 'provider' | 'engine' | 'project' | 'workflow' | 'task'
export type OnboardingStatus = 'active' | 'dismissed' | 'completed'
export type OnboardingSetupMode = 'provider' | 'local'

export interface OnboardingState {
  status: OnboardingStatus
  currentStep: OnboardingStep
  collapsed: boolean
  setupMode: OnboardingSetupMode | null
  providerId: string | null
  engineId: string | null
  projectId: string | null
  workflowId: string | null
  taskId: string | null
  canvasHintSeen: boolean
  completedSteps: OnboardingStep[]
}

interface StorageLike {
  getItem(key: string): string | null
  setItem(key: string, value: string): void
}

export const DEFAULT_ONBOARDING_STATE: OnboardingState = {
  status: 'dismissed',
  currentStep: 'provider',
  collapsed: false,
  setupMode: null,
  providerId: null,
  engineId: null,
  projectId: null,
  workflowId: null,
  taskId: null,
  canvasHintSeen: false,
  completedSteps: [],
}

const statuses = new Set<OnboardingStatus>(['active', 'dismissed', 'completed'])
const steps = new Set<OnboardingStep>(['provider', 'engine', 'project', 'workflow', 'task'])
const setupModes = new Set<OnboardingSetupMode>(['provider', 'local'])
const nullableString = (value: unknown): string | null => typeof value === 'string' && value ? value : null

export function loadOnboardingState(storage: StorageLike | null = typeof window === 'undefined' ? null : window.localStorage): OnboardingState {
  if (!storage) return { ...DEFAULT_ONBOARDING_STATE }
  try {
    const raw = storage.getItem(ONBOARDING_STORAGE_KEY)
    if (!raw) return { ...DEFAULT_ONBOARDING_STATE }
    const value = JSON.parse(raw) as Record<string, unknown>
    if (!statuses.has(value.status as OnboardingStatus) || !steps.has(value.currentStep as OnboardingStep)) {
      return { ...DEFAULT_ONBOARDING_STATE }
    }
    const completedSteps = Array.isArray(value.completedSteps)
      ? value.completedSteps.filter((step): step is OnboardingStep => steps.has(step as OnboardingStep))
      : []
    const status = value.status === 'active' && [...steps].every((step) => completedSteps.includes(step))
      ? 'completed'
      : value.status as OnboardingStatus
    return {
      status,
      currentStep: value.currentStep as OnboardingStep,
      collapsed: typeof value.collapsed === 'boolean' ? value.collapsed : false,
      setupMode: setupModes.has(value.setupMode as OnboardingSetupMode)
        ? value.setupMode as OnboardingSetupMode
        : null,
      providerId: nullableString(value.providerId),
      engineId: nullableString(value.engineId),
      projectId: nullableString(value.projectId),
      workflowId: nullableString(value.workflowId),
      taskId: nullableString(value.taskId),
      canvasHintSeen: typeof value.canvasHintSeen === 'boolean' ? value.canvasHintSeen : false,
      completedSteps,
    }
  } catch {
    return { ...DEFAULT_ONBOARDING_STATE }
  }
}

export function saveOnboardingState(state: OnboardingState, storage: StorageLike | null = typeof window === 'undefined' ? null : window.localStorage) {
  storage?.setItem(ONBOARDING_STORAGE_KEY, JSON.stringify(state))
}

export function shouldOfferOnboarding(
  loaded: boolean,
  userName: string,
  stored: Pick<OnboardingState, 'status'> | null,
) {
  return loaded && !userName.trim() && stored === null
}

export interface OnboardingProvider {
  id: string
  enabled: boolean
  has_key: boolean
  base_url: string
  protocol: string
  protocols?: string[]
  type: string
}

export interface OnboardingProviderType {
  id: string
  auth: string
}

export function isProviderReady(provider: OnboardingProvider, type?: OnboardingProviderType) {
  return Boolean(
    provider.enabled
    && provider.base_url.trim()
    && (type?.auth === 'none' || provider.has_key),
  )
}

export interface OnboardingEngine {
  id: string
  installed: boolean
  configured: boolean
  verified: boolean
  supports_provider: boolean
  provider_protocols: string[]
}

export function isEngineReady(
  engine: OnboardingEngine,
  execution: { engine: string },
) {
  return Boolean(
    execution.engine === engine.id
    && engine.installed
    && engine.configured
    && engine.verified
  )
}

export function buildStarterWorkflow(engine: string, model = '', t: TFunction = zhCNT) {
  return {
    nodes: [
      {
        id: 1,
        type: 'onboarding_analysis',
        title: t('quickStart.analysis'),
        position: { x: 160, y: 220 },
        color: '#0071e3',
        autoStart: false,
        engine,
        model,
        prompt: 'Analyze the task, constraints, and available information. Write an actionable execution plan in Markdown in the language of the task.',
        review: { mode: 'skip', auto: false, maxRetries: 1, engine: '', model: '', prompt: '' },
        inputs: [{
          name: t('quickStart.taskRequirements'),
          type: 'Markdown',
          outputs: [{ name: t('quickStart.plan'), type: 'Markdown' }],
        }],
        outputs: [{ name: t('quickStart.plan'), type: 'Markdown' }],
      },
      {
        id: 2,
        type: 'onboarding_execute',
        title: t('quickStart.execution'),
        position: { x: 520, y: 220 },
        color: '#7c3aed',
        autoStart: false,
        engine,
        model,
        prompt: 'Follow the execution plan, verify the requirements and constraints, and deliver the result in Markdown in the language of the task.',
        review: { mode: 'skip', auto: false, maxRetries: 1, engine: '', model: '', prompt: '' },
        inputs: [{
          name: t('quickStart.plan'),
          type: 'Markdown',
          outputs: [{ name: t('quickStart.result'), type: 'Markdown' }],
        }],
        outputs: [{ name: t('quickStart.result'), type: 'Markdown' }],
      },
    ],
    connections: [{ from: 1, fromPort: 0, to: 2, toPort: 0 }],
  }
}
