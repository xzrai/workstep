import { useId, useRef, useState } from 'react'
import { roundtableApi } from '../../api/roundtable'
import { useGatewayProjectPermissions } from '../../hooks/useGatewayProjectPermissions'
import { localizeErrorDisplay, useI18n } from '../../i18n'
import { useProjectStore } from '../../stores/projectStore'
import { copyText } from '../../utils/clipboard'
import Button from '../Button'
import ConfirmDialog from '../ConfirmDialog'
import Field from '../Field'
import Icon from '../Icon'
import MarkdownMessage from '../MarkdownMessage'
import MarkdownTaskLink from '../MarkdownTaskLink'
import Select from '../Select'
import './RoundtableBoardTaskDialog.css'

export default function RoundtableBoardTaskDialog({ topicId, title, content, projectId, sessionId, onClose }: {
  topicId: string
  title: string
  content: string
  projectId: string
  sessionId: string
  onClose: () => void
}) {
  const { t } = useI18n()
  const { can } = useGatewayProjectPermissions(projectId)
  const project = useProjectStore(state => state.projects.find(item => item.id === projectId))
  const workflows = project?.workflows.filter(workflow => !workflow.deleted) ?? []
  const [workflowId, selectWorkflow] = useState('')
  const [taskId, setTaskId] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [copyState, setCopyState] = useState<'idle' | 'copied' | 'failed'>('idle')
  const pending = useRef(false)
  const field = useId()

  const canHandoff = can('task.create') && !taskId
  const createTask = async () => {
    if (!canHandoff || !workflows.some(workflow => workflow.id === workflowId) || pending.current) return
    pending.current = true
    setBusy(true)
    setError('')
    try {
      const task = await roundtableApi.handoffBoard(sessionId, projectId, topicId, workflowId, content)
      setTaskId(task.task_id)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      pending.current = false
      setBusy(false)
    }
  }

  const copyLabel = t(copyState === 'copied' ? 'common.copied' : 'common.copy')

  return <ConfirmDialog open title={t('taskList.createTask')} showClose width={600}
    className="roundtable-board-task-dialog" hideFooter
    onConfirm={() => void createTask()} onCancel={() => { if (!pending.current) onClose() }}
    footer={canHandoff ? <div className="roundtable-board-task-handoff">
      <Field htmlFor={field} label={t('share.workflowLabel')} help={workflows.length ? undefined : t('onboarding.workflowRequired')}>
        <Select id={field} value={workflowId} disabled={busy} onChange={event => selectWorkflow(event.target.value)}>
          <option value="">—</option>
          {workflows.map(workflow => <option value={workflow.id} key={workflow.id}>{workflow.name}</option>)}
        </Select>
      </Field>
      <Button variant="primary" loading={busy} disabled={!workflowId} onClick={() => void createTask()}>
        {t('taskList.createTask')}
      </Button>
    </div> : taskId ? <div className="roundtable-board-task-result">
      <MarkdownTaskLink target={{ projectId, taskId }} className="roundtable-board-task-open">
        {t('schedules.openTask')}<Icon name="arrow-right" size={14} />
      </MarkdownTaskLink>
    </div> : undefined}>
    <div className="roundtable-board-task-heading">
      <Icon name={taskId ? 'check' : 'clipboard-list'} className={taskId ? 'roundtable-board-task-created' : undefined} />
      <h2>{title}</h2>
      <Button type="button" variant="icon" title={copyLabel} aria-label={copyLabel} disabled={!content.trim()}
        onClick={async () => setCopyState(await copyText(content) ? 'copied' : 'failed')}>
        <Icon name={copyState === 'copied' ? 'check' : 'copy'} />
      </Button>
    </div>
    {content && <MarkdownMessage projectId={projectId} content={content} className="roundtable-board-task-document" />}
    {copyState === 'failed' && <p role="alert">{t('meta.copyFailed')}</p>}
    {error && <p role="alert">{localizeErrorDisplay(error)}</p>}
  </ConfirmDialog>
}
