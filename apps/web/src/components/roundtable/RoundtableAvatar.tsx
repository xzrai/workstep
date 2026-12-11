import RoundtableShapeAvatar from './RoundtableShapeAvatar'
import type { MemberAppearance } from './roundtableAvatars'
import Icon from '../Icon'

const roles = {
  host: 'audio-lines',
  planner: 'compass',
  product: 'layers',
  engineering: 'code-xml',
  design: 'panels-top-left',
  qa: 'list-checks',
  expert: 'circle-help',
  user: 'user',
  member: 'message-circle',
} as const

const roleAliases: Readonly<Record<string, keyof typeof roles>> = {
  dev: 'engineering', developer: 'engineering', 研发: 'engineering',
  planning: 'planner', plan: 'planner', 规划师: 'planner',
  产品: 'product', 测试: 'qa', 顾问: 'expert', 评审: 'expert',
}

const specialties = [
  ['design', /体验|交互|视觉|设计师|\b(?:ux|ui|designer|design)\b/i],
  ['product', /产品|\bproduct\b/i],
  ['engineering', /架构|研发|工程|开发|\b(?:architect(?:ure)?|engineer(?:ing)?|developer)\b/i],
  ['qa', /测试|质量|\b(?:qa|test(?:ing)?)\b/i],
  ['planner', /规划|策划|\bplan(?:ning|ner)?\b/i],
  ['expert', /顾问|评审|\b(?:expert|reviewer)\b/i],
] as const

export function roundtableRoleDescription(role: string, name: string): string | undefined {
  const key = role.trim().toLowerCase()
  if (Object.hasOwn(roles, key) || Object.hasOwn(roleAliases, key) || role.trim() === name.trim()) return undefined
  return role
}

export function roundtableRole(role?: string, name?: string): keyof typeof roles {
  const key = role?.trim().toLowerCase() ?? ''
  if (Object.hasOwn(roles, key)) return key as keyof typeof roles
  if (Object.hasOwn(roleAliases, key)) return roleAliases[key]
  return specialties.find(([, pattern]) => pattern.test(name ?? ''))?.[0]
    ?? specialties.find(([, pattern]) => pattern.test(key))?.[0] ?? 'member'
}

export default function RoundtableAvatar({ role, name, initials, appearance, compact = false }: {
  appearance?: MemberAppearance & { id?: string; enabled?: boolean }
  role?: string
  name?: string
  initials?: string
  compact?: boolean
}) {
  const key = roundtableRole(role, name)
  return <span className={compact ? 'roundtable-role-avatar' : 'roundtable-message-avatar'} data-role={key} aria-hidden="true">
    {appearance ? <RoundtableShapeAvatar appearance={appearance} ambient={appearance.enabled !== false} motionSeed={appearance.id ?? name} /> : initials || <Icon name={roles[key]} />}
  </span>
}
