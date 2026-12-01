import { useEffect, useId, useRef, useState } from 'react'
import { roundtableApi, type RoundtableEntry, type RoundtablePlan } from '../../api/roundtable'
import { useGatewayProjectPermissions } from '../../hooks/useGatewayProjectPermissions'
import { localizeErrorDisplay, useI18n } from '../../i18n'
import { useProjectStore } from '../../stores/projectStore'
import { copyText } from '../../utils/clipboard'
import Button from '../Button'
import ConfirmDialog from '../ConfirmDialog'
import DesktopTaskLink from '../DesktopTaskLink'
import Field from '../Field'
import Icon from '../Icon'
import MarkdownMessage from '../MarkdownMessage'
import Select from '../Select'
import StatusBadge from '../StatusBadge'
import './RoundtablePlanDialog.css'

export default function RoundtablePlanDialog({ entry, projectId, sessionId, onClose, readOnly = false }: {
  entry: RoundtableEntry
  projectId: string
  sessionId: string
  onClose: () => void
  readOnly?: boolean
}) {
  const { t } = useI18n()
  const { can } = useGatewayProjectPermissions(projectId)
  const project = useProjectStore(state => state.projects.find(item => item.id === projectId))
  const workflows = project?.workflows.filter(workflow => !workflow.deleted) ?? []
  const [workflowId, selectWorkflow] = useState('')
  const [plan, setPlan] = useState<RoundtablePlan>()
  const [taskId, setTaskId] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [copyState, setCopyState] = useState<'idle' | 'copied' | 'failed'>('idle')
  const pending = useRef(false)
  const field = useId()

  useEffect(() => {
    let active = true
    void roundtableApi.getPlan(sessionId, projectId, entry.id).then(value => {
      if (active) setPlan(value)
    }).catch(reason => {
      if (active) setError(reason instanceof Error ? reason.message : String(reason))
    })
    return () => { active = false }
  }, [entry.id, projectId, sessionId])

  const canHandoff = !readOnly && can('task.create') && plan?.status === 'current' && workflows.length > 0 && !taskId
  const createTask = async () => {
    if (!canHandoff || !workflows.some(workflow => workflow.id === workflowId) || pending.current) return
    pending.current = true
    setBusy(true)
    setError('')
    try {
      const task = await roundtableApi.handoffPlan(sessionId, projectId, entry.id, workflowId)
      setTaskId(task.task_id)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason))
      void roundtableApi.getPlan(sessionId, projectId, entry.id).then(setPlan).catch(() => undefined)
    } finally {
      pending.current = false
      setBusy(false)
    }
  }

  const content = plan?.content ?? entry.content
  const heading = content.match(/^(?:[ \t]*\r?\n)*#{1,2}[ \t]+([^\r\n]+?)(?:[ \t]+#+)?[ \t]*(?:\r?\n|$)/)
  const headingText = heading?.[1].trim()
  const plainHeading = headingText && !/[\[\]*_`<>]/.test(headingText) ? headingText : undefined
  const documentTitle = plainHeading || plan?.title
  const body = plainHeading && heading ? content.slice(heading[0].length).trimStart() : content
  const stale = (plan?.status ?? entry.status) === 'stale'
  const copyLabel = t(copyState === 'copied' ? 'common.copied' : 'common.copy')

  return <ConfirmDialog open title={t('roundtable.plan')} showClose width={600}
    className="roundtable-plan-dialog" hideFooter
    onConfirm={() => void createTask()} onCancel={() => { if (!pending.current) onClose() }}
    footer={canHandoff ? <div className="roundtable-plan-handoff">
      <Field htmlFor={field} label={t('share.workflowLabel')}>
        <Select id={field} value={workflowId} disabled={busy} onChange={event => selectWorkflow(event.target.value)}>
          <option value="">—</option>
          {workflows.map(workflow => <option value={workflow.id} key={workflow.id}>{workflow.name}</option>)}
        </Select>
      </Field>
      <Button variant="primary" loading={busy} disabled={!workflowId} onClick={() => void createTask()}>
        {t('taskList.createTask')}
      </Button>
    </div> : undefined}>
    <div className="roundtable-plan-heading">
      <Icon name="file" />
      {documentTitle && <h2>{documentTitle}</h2>}
      <Button type="button" variant="icon" title={copyLabel} aria-label={copyLabel} disabled={!content.trim()}
        onClick={async () => setCopyState(await copyText(content) ? 'copied' : 'failed')}>
        <Icon name={copyState === 'copied' ? 'check' : 'copy'} />
      </Button>
    </div>
    {stale && <StatusBadge status="waiting" label={t('roundtable.needsReview')} />}
    {body && <MarkdownMessage projectId={projectId} content={body} className="roundtable-plan-document" />}
    {copyState === 'failed' && <p role="alert">{t('meta.copyFailed')}</p>}
    {error && <p role="alert">{localizeErrorDisplay(error)}</p>}
    {taskId && <DesktopTaskLink target={{ projectId, taskId }}>{t('schedules.openTask')}</DesktopTaskLink>}
  </ConfirmDialog>
}
