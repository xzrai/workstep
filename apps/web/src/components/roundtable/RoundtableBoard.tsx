import type { RoundtableSnapshot } from '../../api/roundtable'
import { useI18n } from '../../i18n'
import Button from '../Button'
import Icon from '../Icon'
import MarkdownMessage from '../MarkdownMessage'

export default function RoundtableBoard({ topic, members, execution, question, projectId, onLocate, onCreateTask, onExample }: {
  topic: RoundtableSnapshot['topic']
  members: RoundtableSnapshot['members']
  execution?: Pick<RoundtableSnapshot, 'active_round_id' | 'active_round_ids' | 'rounds' | 'paused' | 'live_assignments' | 'resume_from_round_id' | 'messages'> | null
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

  const history = topic.assignments ?? []
  const assignments = history.filter(item => !item.cancelled)
  const deliveries = topic.entries.filter(entry => entry.kind === 'suggestion' || entry.kind === 'assumption')
  const roster = new Map(members.map(member => [member.id, member]))
  const visibleAssignments = history.filter(item => !item.cancelled || roster.get(item.agent_id)?.enabled === false || !roster.has(item.agent_id))
  const liveJobs = execution?.live_assignments ?? []
  const participantIds = new Set([...visibleAssignments, ...deliveries, ...liveJobs].map(item => item.agent_id))
  const participants = members.filter(member => member.role !== 'host' && participantIds.has(member.id))
    .map(member => ({ id: member.id, name: member.name, role: member.role, inactive: member.enabled === false }))
  for (const id of participantIds) {
    if (id && id !== 'host' && !roster.has(id)) {
      const name = topic.departed_member_names?.[id] || execution?.messages.findLast(
        message => message.role === 'assistant' && message.agent_id === id && message.author_name,
      )?.author_name || id
      participants.push({ id, name, role: '', inactive: true })
    }
  }
  participants.sort((a, b) => Number(a.inactive) - Number(b.inactive))
  const delivered = assignments.every(item => !item.issue && deliveries.some(entry =>
    entry.agent_id === item.agent_id && entry.round_id === item.round_id &&
    (entry.work_key ?? roster.get(item.agent_id)?.name) ===
      (item.work_key ?? roster.get(item.agent_id)?.name)))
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
        const jobs = liveJobs.filter(job => job.agent_id === member.id && !member.inactive)
        const duties = [...new Set([...visibleAssignments, ...jobs].filter(item => item.agent_id === member.id).map(item => item.task))]
        return <article key={member.id} className="roundtable-board-card" data-inactive={member.inactive || undefined}>
          <strong>{member.inactive ? <s>{member.name}</s> : member.name}</strong>
          {jobs.map(job => <div className="roundtable-job-status" key={JSON.stringify([job.round_id, job.work_key])}>
            {job.status === 'running' && <span className="task-status-spinner" aria-hidden="true" />}
            <span>{t(`roundtable.jobStatus.${job.status}`, {
              members: job.waiting_for.map(id => roster.get(id)?.name || topic.departed_member_names?.[id] || id).join(t('roundtable.memberSeparator')),
            })}{jobs.length > 1 && ` · ${job.task}`}</span>
          </div>)}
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
