import type { RoundtableSnapshot } from '../../api/roundtable'
import { useI18n } from '../../i18n'
import Button from '../Button'
import Icon from '../Icon'
import MarkdownMessage from '../MarkdownMessage'

export default function RoundtableBoard({ topic, members, execution, question, projectId, onLocate, onCreateTask, onExample }: {
  topic: RoundtableSnapshot['topic']
  members: RoundtableSnapshot['members']
  execution?: Pick<RoundtableSnapshot, 'active_round_id' | 'active_round_ids' | 'rounds' | 'paused' | 'resume_from_round_id'> | null
  question?: string
  projectId: string
  onLocate: (id: string) => void
  onCreateTask?: () => void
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

  const assignments = (topic.assignments ?? []).filter(item => !item.cancelled)
  const deliveries = topic.entries.filter(entry => entry.kind === 'suggestion' || entry.kind === 'assumption')
  const participants = members.filter(member => member.role !== 'host' && (
    assignments.some(item => item.agent_id === member.id) || deliveries.some(entry => entry.agent_id === member.id)
  ))
  const memberNames = new Map(members.map(member => [member.id, member.name]))
  const delivered = assignments.every(item => !item.issue && deliveries.some(entry =>
    entry.agent_id === item.agent_id && entry.round_id === item.round_id &&
    (entry.work_key ?? memberNames.get(item.agent_id)) ===
      (item.work_key ?? memberNames.get(item.agent_id))))
  const active = execution?.active_round_id || execution?.active_round_ids?.length
  const queued = execution?.rounds.some(round => round.status === 'queued')
  const complete = topic.goal_complete && topic.summary && delivered && !active && !queued && !execution?.resume_from_round_id
  const goal = topic.goal || topic.round_goal || topic.board || topic.title

  return <section className="roundtable-board" aria-label={t('roundtable.board')}>
    <header className="roundtable-topic">
      {icon}<div><span>{t('roundtable.topic')}</span><h2>{topic.title}</h2></div>
    </header>
    <section className="roundtable-board-shared roundtable-board-section">
      <h3>{t('roundtable.overallGoal')}</h3>
      <MarkdownMessage projectId={projectId} content={goal} />
    </section>
    {complete && <section className="roundtable-board-result">
      <div className="roundtable-result-copy">
        <h3>{t('roundtable.completionSummary')}</h3>
        <MarkdownMessage projectId={projectId} content={topic.summary!} />
      </div>
    </section>}
    {participants.length > 0 && <section className="roundtable-board-section">
      <h3>{t('roundtable.assignments')}</h3>
      <div className="roundtable-board-grid">{participants.map(member => {
        const latest = deliveries.findLast(entry => entry.agent_id === member.id)
        const duties = [...new Set(assignments.filter(item => item.agent_id === member.id).map(item => item.task))]
        return <article key={member.id} className="roundtable-board-card">
          <strong>{member.name}</strong>
          <div className="roundtable-board-field">{t('roundtable.responsibility')}</div>
          <MarkdownMessage projectId={projectId} content={duties.join('\n\n') || latest?.task || member.role} />
          <div className="roundtable-board-field">{t('roundtable.latestDelivery')}</div>
          {latest ? <><MarkdownMessage projectId={projectId} content={latest.content} />
            <Button variant="ghost" size="sm" onClick={() => onLocate(latest.result_message_id || latest.source_ids?.[0] || latest.id)}>{t('roundtable.viewSource')}</Button></>
            : <span>{t('roundtable.noDelivery')}</span>}
        </article>
      })}</div>
    </section>}
    {onCreateTask && <div><Button size="sm" onClick={onCreateTask}>
      <Icon name="plus" />{t('taskList.createTask')}
    </Button></div>}
  </section>
}
