import type { CSSProperties, ReactNode } from 'react'

interface ComposerTarget {
  id: string
  label: string
  title?: string
  color?: string
  role?: string
  status?: ReactNode
  coordinator?: boolean
}

export default function ComposerTargetTabs({ targets, selectedId, onSelect, label, className }: {
  targets: ComposerTarget[]
  selectedId?: string
  onSelect?: (id: string) => void
  label?: string
  className?: string
}) {
  return <div className={className ? `step-target-tabs ${className}` : 'step-target-tabs'}
    role={label ? 'group' : undefined} aria-label={label}>
    {targets.map(target => <button key={target.id} type="button"
      className={target.coordinator ? 'task-chat-coordinator-tab' : 'task-chat-step-tab'}
      data-role={target.role} aria-pressed={target.id === selectedId} title={target.title}
      style={target.color ? { '--step-color': target.color } as CSSProperties : undefined}
      onClick={() => onSelect?.(target.id)}>
      {target.status}{target.label}
    </button>)}
  </div>
}
