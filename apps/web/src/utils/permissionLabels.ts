import type { TFunction, TKey } from '../i18n'
import type { PermissionConfigOption } from './enginePermissions'

const localizedEngines = new Set(['codex', 'codex_sdk', 'claude', 'claude_agent_sdk', 'qoder_sdk', 'pydantic_ai', 'opencode', 'antigravity', 'codebuddy'])

// Legacy fallback when backend metadata omits label_key. Presentation only.
function legacyChoiceKey(engine: string, field: string, value: string): string | undefined {
  if (!localizedEngines.has(engine)) return undefined
  if (!value) return 'engineDefault'
  if (engine === 'codex' || engine === 'codex_sdk') {
    if (field === 'sandbox' || field === 'sandbox_mode') return ({ 'read-only': 'readOnly', 'workspace-write': 'workspaceWrite', 'danger-full-access': 'fullAccess' } as Record<string, string>)[value]
    return ({ 'on-request': 'standard', never: 'noAsk', 'on-failure': 'onFailure', 'full-auto': 'autoReview', untrusted: 'untrusted', auto_review: 'autoReview', deny_all: 'noEscalation' } as Record<string, string>)[value]
  }
  if (field !== 'permission_mode') return undefined
  if (engine === 'pydantic_ai') return ({ full: 'direct', auto: 'riskAsk', 'read-only': 'writeAsk' } as Record<string, string>)[value]
  if (['claude', 'claude_agent_sdk', 'qoder_sdk', 'codebuddy'].includes(engine)) return ({ manual: 'standard', default: 'standard', acceptEdits: 'autoEdit', plan: 'plan', auto: 'autoReview', dontAsk: 'noAsk', bypassPermissions: 'bypass' } as Record<string, string>)[value]
  if (engine === 'opencode') return ({ allow: 'allow', ask: 'ask', deny: 'deny' } as Record<string, string>)[value]
  if (engine === 'antigravity') return ({ default: 'engineDefault', auto: 'autoReview', 'accept-edits': 'autoEdit', bypassPermissions: 'bypass' } as Record<string, string>)[value]
  return undefined
}

export function permissionFieldName(
  engine: string,
  field: Pick<PermissionConfigOption, 'id' | 'name' | 'label_key'>,
  t?: TFunction,
): string {
  if (!t) return field.name
  if (field.label_key) return t(('enginePermission.' + field.label_key) as TKey)
  if (!localizedEngines.has(engine)) return field.name
  if ((engine === 'codex' || engine === 'codex_sdk') && (field.id === 'sandbox' || field.id === 'sandbox_mode')) return t('enginePermission.sandbox')
  if (['permission_mode', 'approval_mode', 'approval_policy'].includes(field.id)) return t('enginePermission.approval')
  return field.name
}

export function permissionChoice(
  engine: string,
  field: Pick<PermissionConfigOption, 'id' | 'show_native_value'>,
  choice: { value: string | boolean; name: string; description?: string; label_key?: string; native_label?: string },
  t?: TFunction,
) {
  const key = choice.label_key || (typeof choice.value === 'string' ? legacyChoiceKey(engine, field.id, choice.value) : undefined)
  const description = t && key && key !== 'engineDefault' ? t(('enginePermission.' + key + 'Hint') as TKey) : choice.description
  const showNative = typeof field.show_native_value === 'boolean'
    ? field.show_native_value
    : ['claude', 'claude_agent_sdk'].includes(engine) && field.id === 'permission_mode'
  const nativeMode = showNative && typeof choice.value === 'string' && choice.value
    ? choice.native_label || (choice.value === 'manual' ? 'manual / default' : choice.value)
    : ''
  return {
    name: t && key ? t(('enginePermission.' + key) as TKey) : choice.name,
    description: nativeMode ? [nativeMode, description].filter(Boolean).join(' · ') : description,
  }
}

export function visiblePermissionFields<
  T extends {
    key: string
    settings_hidden?: boolean
    settings_hidden_values?: string[]
    options?: { value: string }[] | null
  },
>(engine: string, fields: T[]): T[] {
  return fields
    .filter((field) => {
      if (field.settings_hidden === true) return false
      if (field.settings_hidden === undefined && engine === 'pydantic_ai' && field.key === 'sandbox') return false
      return true
    })
    .map((field) => {
      if (Array.isArray(field.settings_hidden_values)) {
        if (field.settings_hidden_values.length === 0 || !field.options) return field
        const hidden = new Set(field.settings_hidden_values)
        return { ...field, options: field.options.filter((option) => !hidden.has(option.value)) }
      }
      if (['claude', 'claude_agent_sdk', 'antigravity'].includes(engine) && field.key === 'permission_mode') {
        return { ...field, options: field.options?.filter((option) => option.value !== 'plan') }
      }
      if (engine === 'pydantic_ai' && field.key === 'permission_mode') {
        return { ...field, options: field.options?.filter((option) => ['full', 'auto', 'read-only'].includes(option.value)) }
      }
      return field
    })
}

export function permissionFormValues(engine: string, values: Record<string, string>): Record<string, string> {
  if (engine !== 'pydantic_ai' || values.permission_mode !== 'legacy') return values
  return { ...values, permission_mode: ({ 'read-only': 'read-only', 'workspace-write': 'auto', 'danger-full-access': 'full' } as Record<string, string>)[values.sandbox] || 'auto' }
}
