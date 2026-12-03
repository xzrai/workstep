import type { RoundtableEntry, RoundtableSnapshot } from '../../api/roundtable'
import { useI18n } from '../../i18n'
import Button from '../Button'
import Icon from '../Icon'
import MarkdownMessage from '../MarkdownMessage'

const evidenceKinds = ['fact', 'assumption', 'decision'] as const

export default function RoundtableBoard({ topic, members, question, projectId, onLocate, onPlan, onExample }: {
  topic: RoundtableSnapshot['topic']
  members: RoundtableSnapshot['members']
  question?: string
  projectId: string
  onLocate: (id: string) => void
  onPlan: (plan: RoundtableEntry) => void
  onExample?: (content: string) => void
}) {
  const { t } = useI18n()
  const icon = <span className="roundtable-board-icon"><Icon name="clipboard-list" size={20} /></span>
  if (!topic) return <section className="roundtable-board roundtable-board-empty" aria-label={t('roundtable.board')}>
    {icon}
    {question ? <div className="roundtable-board-question"><MarkdownMessage projectId={projectId} content={question} /></div>
      : <h2>{t('roundtable.welcome')}</h2>}
    {!question && onExample && <div className="roundtable-board-examples">
      <Button size="sm" onClick={() => onExample(t('roundtable.planningExamplePrompt'))}>{t('roundtable.planningExample')}<Icon name="arrow-right" /></Button>
      <Button size="sm" onClick={() => onExample(t('roundtable.reviewExamplePrompt'))}>{t('roundtable.reviewExample')}<Icon name="arrow-right" /></Button>
    </div>}
  </section>

  const membersById = new Map(members.map(member => [member.id, member]))
  const assignments = (topic.assignments ?? []).flatMap(assignment => {
    const member = membersById.get(assignment.agent_id)
    if (!member || assignment.cancelled || !assignment.task?.trim()) return []
    return [{ name: member.name, task: assignment.task,
      key: JSON.stringify([assignment.round_id, assignment.agent_id, assignment.work_key]) }]
  })
  const isCoordinatorEntry = (entry: RoundtableEntry) => !entry.agent_id || membersById.get(entry.agent_id)?.role === 'host'
  const conclusion = topic.entries.filter(entry => entry.kind === 'conclusion' && isCoordinatorEntry(entry))
  const plan = topic.plan ?? topic.entries.find(entry => entry.kind === 'plan')
  const sources = (entry: RoundtableEntry) => entry.source_ids?.length ? <div className="roundtable-source-links">
    {entry.source_ids.map((id, index) => <Button key={id} variant="ghost" size="sm" onClick={() => onLocate(id)}
      title={id}>{t('roundtable.viewSource')}{entry.source_ids!.length > 1 ? ` ${index + 1}` : ''}<Icon name="arrow-right" /></Button>)}
  </div> : null

  return <section className="roundtable-board" aria-label={t('roundtable.board')}>
    <header className="roundtable-topic">
      {icon}
      <div><span>{t('roundtable.topic')}</span><h2>{topic.title}</h2></div>
    </header>
    {(topic.board || topic.summary) && <section className="roundtable-board-shared" aria-label={t('roundtable.board')}>
      <MarkdownMessage projectId={projectId} content={topic.board || topic.summary || ''} />
    </section>}
    {assignments.length > 0 && <section className="roundtable-board-section">
      <h3>{t('roundtable.assignments')}</h3>
      <ul className="roundtable-board-assignments" role="list">
        {assignments.map(({ key, name, task }) => <li key={key}>
          <strong>{name}</strong>
          <MarkdownMessage projectId={projectId} content={task} />
        </li>)}
      </ul>
    </section>}
    {evidenceKinds.map(kind => {
      const entries = topic.entries.filter(entry => entry.kind === kind && isCoordinatorEntry(entry))
      return entries.length > 0 && <section key={kind} className="roundtable-board-section">
        <h3>{t(`roundtable.${kind}`)}</h3>
        <div className="roundtable-board-grid">{entries.map(entry => <article key={entry.id} className="roundtable-board-card">
          {entry.status === 'stale' && <span className="roundtable-card-state">{t('roundtable.needsReview')}</span>}
          <MarkdownMessage projectId={projectId} content={entry.content} />{sources(entry)}
        </article>)}</div>
      </section>
    })}
    {((topic.summary && topic.summary !== topic.board) || conclusion.length > 0 || plan) && <section className="roundtable-board-result">
      <div className="roundtable-result-copy">
        <h3>{t('roundtable.conclusion')}</h3>
        {topic.summary && topic.summary !== topic.board && <MarkdownMessage projectId={projectId} content={topic.summary} />}
        {conclusion.map(entry => <div key={entry.id}><MarkdownMessage projectId={projectId} content={entry.content} />{sources(entry)}</div>)}
      </div>
      {plan && <Button size="sm" onClick={() => onPlan({ ...plan, kind: 'plan' })}>
        <Icon name="file" />{t('roundtable.viewPlan')}<Icon name="arrow-right" />
      </Button>}
    </section>}
  </section>
}
