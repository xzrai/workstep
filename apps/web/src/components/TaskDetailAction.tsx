import type { MouseEventHandler, ReactNode } from 'react'
import Button from './Button'
import Icon, { type IconName } from './Icon'
import Spinner from './Spinner'
import './TaskDetailAction.css'

interface Props {
  icon: IconName
  label: string
  className: string
  open: boolean
  active?: boolean
  busy?: boolean
  onClick: MouseEventHandler<HTMLButtonElement>
  children?: ReactNode
}

export default function TaskDetailAction({ icon, label, className, open, active, busy, onClick, children }: Props) {
  return <Button type="button" variant="icon" className={`task-detail-action ${className}`}
    title={label} aria-label={label} aria-haspopup="dialog" aria-expanded={open} aria-busy={busy}
    data-active={active || undefined} onPointerDown={event => event.stopPropagation()}
    onClick={event => { event.stopPropagation(); onClick(event) }}>
    {busy ? <Spinner size={16} /> : <Icon name={icon} />}
    {children}
  </Button>
}
