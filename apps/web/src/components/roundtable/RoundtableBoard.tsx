import type { RoundtableEntry, RoundtableSnapshot } from '../../api/roundtable'
import { useI18n } from '../../i18n'
import Button from '../Button'
import Icon from '../Icon'
import MarkdownMessage from '../MarkdownMessage'
import Spinner from '../Spinner'

const evidenceKinds = ['fact', 'assumption', 'decision'] as const

export default function RoundtableBoard({ topic, members, activeAgentIds, question, projectId, onLocate, onPlan, onExample }: {
  topic: RoundtableSnapshot['topic']
  members: RoundtableSnapshot['members']
  activeAgentIds?: ReadonlySet<string>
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

  const assignments = new Map(topic.assignments?.map(item => [item.agent_id, item]))
  const replies = new Map<string, RoundtableEntry>()
  for (const entry of topic.entries) {
    if (!entry.agent_id || !(entry.kind === 'suggestion' || (entry.kind === 'assumption' && entry.round_id))) continue
    const assignedRound = assignments.get(entry.agent_id)?.round_id
    if (!assignedRound || entry.round_id === assignedRound) replies.set(entry.agent_id, entry)
  }
  const participants = members.filter(member => member.role !== 'host'
    && (assignments.has(member.id) || replies.has(member.id) || activeAgentIds?.has(member.id)))
  const conclusion = topic.entries.filter(entry => entry.kind === 'conclusion')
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
    {participants.length > 0 && <section className="roundtable-board-section">
      <h3>{t('roundtable.assignments')}</h3>
      <div className="roundtable-board-grid">
        {participants.map(member => {
          const assignment = assignments.get(member.id)
          const reply = replies.get(member.id)
          const running = activeAgentIds?.has(member.id)
          const issue = assignment?.issue
          const showIssue = issue && issue.round_id === assignment?.round_id
          return <article className="roundtable-board-card" key={member.id}>
            <div className="roundtable-card-heading">
              <strong>{member.name}</strong>
              <span className="roundtable-card-state">
                {running && <Spinner size={12} />}
                {t(running ? 'roundtable.running' : showIssue ? `roundtable.assignmentIssue.${issue.reason}`
                  : reply ? 'roundtable.replied' : 'roundtable.awaitingReply')}
              </span>
            </div>
            {(reply?.content || assignment?.task) && <MarkdownMessage projectId={projectId} content={reply?.content ?? assignment!.task} />}
            {reply && sources(reply)}
          </article>
        })}
      </div>
    </section>}
    {evidenceKinds.map(kind => {
      const entries = topic.entries.filter(entry => entry.kind === kind)
      return entries.length > 0 && <section key={kind} className="roundtable-board-section">
        <h3>{t(`roundtable.${kind}`)}</h3>
        <div className="roundtable-board-grid">{entries.map(entry => <article key={entry.id} className="roundtable-board-card">
          {entry.status === 'stale' && <span className="roundtable-card-state">{t('roundtable.needsReview')}</span>}
          <MarkdownMessage projectId={projectId} content={entry.content} />{sources(entry)}
        </article>)}</div>
      </section>
    })}
    {(topic.summary || conclusion.length > 0 || plan) && <section className="roundtable-board-result">
      <div className="roundtable-result-copy">
        <h3>{t('roundtable.conclusion')}</h3>
        {topic.summary && <MarkdownMessage projectId={projectId} content={topic.summary} />}
        {conclusion.map(entry => <div key={entry.id}><MarkdownMessage projectId={projectId} content={entry.content} />{sources(entry)}</div>)}
      </div>
      {plan && <Button size="sm" onClick={() => onPlan({ ...plan, kind: 'plan' })}>
        <Icon name="file" />{t('roundtable.viewPlan')}<Icon name="arrow-right" />
      </Button>}
    </section>}
  </section>
}
