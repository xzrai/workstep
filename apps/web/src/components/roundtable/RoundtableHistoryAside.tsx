import { useState, type CSSProperties, type ReactNode } from 'react'
import type { RoundtableSnapshot } from '../../api/roundtable'
import { useI18n } from '../../i18n'
import Button from '../Button'
import Icon from '../Icon'
import Spinner from '../Spinner'
import StatusBadge from '../StatusBadge'
import RoundtableAvatar from './RoundtableAvatar'

export default function RoundtableHistoryAside({
  id, expanded, members, activeAgentId, coordinator, status, board, latestMessageByMember, onLocate, onSettings,
}: {
  id: string
  expanded: boolean
  members: RoundtableSnapshot['members']
  activeAgentId?: string | null
  coordinator: string
  status: 'idle' | 'running' | 'paused'
  board?: ReactNode
  latestMessageByMember: ReadonlyMap<string, string>
  onLocate: (id: string) => void
  onSettings: (memberId: string) => void
}) {
  const { t } = useI18n()
  const [selectedId, setSelectedId] = useState<string>()
  const selected = members.find(member => member.id === selectedId)
  const selectedName = selected?.role === 'host' ? coordinator : selected?.name

  return <aside id={id} className="roundtable-history-aside" data-expanded={expanded} aria-label={t('roundtable.members')}>
    <section className="roundtable-seating-section">
      <h3><Icon name="users" />{t('roundtable.members')}</h3>
      {members.length > 0 && <div className="roundtable-seating" data-dense={members.length > 8}>
        <div className="roundtable-seat-table">
          <strong title={selectedName}>{selectedName || t('roundtable.title')}</strong>
          {selected ? <Button size="sm" variant="icon" aria-label={`${selectedName} · ${t('nav.settings')}`}
            onClick={() => onSettings(selected.id)}><Icon name="settings" /></Button>
            : <StatusBadge status={status === 'paused' ? 'waiting' : status} label={t(`roundtable.${status}`)} />}
        </div>
        {members.map((member, index) => {
          const angle = 2 * Math.PI * index / members.length - Math.PI / 2
          const style = {
            '--seat-x': `${50 + 36 * Math.cos(angle)}%`,
            '--seat-y': `${50 + 36 * Math.sin(angle)}%`,
          } as CSSProperties
          const messageId = latestMessageByMember.get(member.id)
          const name = member.role === 'host' ? coordinator : member.name
          return <Button key={member.id} size="sm" variant="ghost" className="roundtable-seat" style={style}
            aria-pressed={member.id === selectedId} title={name}
            onClick={() => { setSelectedId(member.id); if (messageId) onLocate(messageId) }}>
            <span className="roundtable-seat-avatar">
              <RoundtableAvatar role={member.role} compact />
              {member.id === activeAgentId && <Spinner size={12} />}
            </span>
            <span className="roundtable-seat-name">{name}</span>
          </Button>
        })}
      </div>}
    </section>
    {board && <div className="roundtable-aside-board">{board}</div>}
  </aside>
}
