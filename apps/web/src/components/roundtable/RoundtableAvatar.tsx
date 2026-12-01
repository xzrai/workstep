import Icon from '../Icon'

const roles = {
  host: 'audio-lines',
  planner: 'compass',
  product: 'layers',
  engineering: 'code-xml',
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

export function roundtableRole(role?: string): keyof typeof roles {
  const key = role?.trim().toLowerCase() ?? ''
  if (Object.hasOwn(roles, key)) return key as keyof typeof roles
  return Object.hasOwn(roleAliases, key) ? roleAliases[key] : 'member'
}

export default function RoundtableAvatar({ role, initials, compact = false }: {
  role?: string
  initials?: string
  compact?: boolean
}) {
  const key = roundtableRole(role)
  return <span className={compact ? 'roundtable-role-avatar' : 'roundtable-message-avatar'} data-role={key} aria-hidden="true">
    {initials || <Icon name={roles[key]} />}
  </span>
}
