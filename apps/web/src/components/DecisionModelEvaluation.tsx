import { useEffect, useRef, useState } from 'react'
import { decisionModelsApi as api, type DecisionDraft, type DecisionEvaluation, type DecisionEvaluationStep } from '../api/decisionModels'
import { localizeErrorDisplay, useI18n } from '../i18n'
import Button from './Button'
import Spinner from './Spinner'
import './DecisionModelEvaluation.css'

export default function DecisionModelEvaluation({ draft, disabled, label, onRunningChange }: {
  draft: DecisionDraft; disabled: boolean; label?: string; onRunningChange?: (running: boolean) => void
}) {
  const { t } = useI18n()
  const [job, setJob] = useState<DecisionEvaluation | null>(null)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const alive = useRef(false), version = useRef(0)
  const onRunning = useRef(onRunningChange)
  onRunning.current = onRunningChange
  const active = job?.state === 'running' || job?.state === 'cancelling'
  const source = JSON.stringify([draft.mode, draft.managed_model, draft.base_url, draft.model, draft.api_key])
  const previousSource = useRef(source)
  useEffect(() => {
    if (previousSource.current === source) return
    previousSource.current = source
    if (!active) { version.current++; setJob(null); setError('') }
  }, [source, active])
  useEffect(() => {
    alive.current = true
    const controller = new AbortController(), current = version.current
    void api.evaluation(controller.signal).then(value => {
      if (alive.current && current === version.current) setJob(value)
    }, () => { /* A fresh test can retry reading an unavailable job status. */ })
    return () => { alive.current = false; version.current++; controller.abort(); onRunning.current?.(false) }
  }, [])
  useEffect(() => { onRunning.current?.(active || pending) }, [active, pending])
  useEffect(() => {
    if (!active) return
    let stopped = false
    let timer: ReturnType<typeof setTimeout>
    const controller = new AbortController(), current = version.current, identifier = job.id
    const poll = async () => {
      try {
        const value = await api.evaluation(controller.signal)
        if (!stopped && current === version.current) {
          if (value?.id === identifier) { setJob(value); setError('') }
          else { setJob(null); setError(t('decisionEvaluation.missing')) }
        }
      } catch (e) {
        if (!stopped) setError(e instanceof Error ? e.message : t('decisionEvaluation.readFailed'))
      }
      if (!stopped) timer = setTimeout(() => void poll(), 1000)
    }
    timer = setTimeout(() => void poll(), 1000)
    return () => { stopped = true; controller.abort(); clearTimeout(timer) }
  }, [active, job?.id, t])
  const start = async () => {
    const current = ++version.current
    setPending(true); setError('')
    try {
      const value = await api.startEvaluation(draft)
      if (alive.current && current === version.current) setJob(value)
    } catch (e) {
      if (alive.current) setError(e instanceof Error ? e.message : t('decisionEvaluation.startFailed'))
    } finally { if (alive.current) setPending(false) }
  }
  const cancel = async () => {
    if (!job) return
    const identifier = job.id
    setPending(true); setError('')
    try {
      const value = await api.cancelEvaluation(identifier)
      if (alive.current) setJob(previous => previous?.id === identifier ? value : previous)
    } catch (e) {
      if (alive.current) setError(e instanceof Error ? e.message : t('decisionEvaluation.cancelFailed'))
    } finally { if (alive.current) setPending(false) }
  }
  const planText = (steps: DecisionEvaluationStep[]) => steps.map(s => s.command_id + (s.option ? ` (${s.option})` : '')).join(' → ') || '—'
  return <section className="decision-evaluation decision-block" aria-label={t('decisionEvaluation.title')}>
    <div className="decision-block-head"><div><h2>{t('decisionEvaluation.title')}</h2><p>{job ? job.model : t('decisionEvaluation.cases', { count: 166 })}</p></div>
      <div className="decision-evaluation-actions">
        {active ? <Button disabled={pending || job.state === 'cancelling'} loading={pending} onClick={() => void cancel()}>{t('decisionEvaluation.cancel')}</Button>
          : <Button disabled={disabled || pending} loading={pending} onClick={() => void start()}>{label ?? t('decisionEvaluation.test')}</Button>}
      </div>
    </div>
    {job && <div className="decision-evaluation-result">
      <div className="decision-evaluation-progress" role="status">{active && <Spinner />}<span>{t(`decisionEvaluation.${job.state}`)}</span><span>{job.completed} / {job.total}</span></div>
      <progress value={job.completed} max={job.total} aria-label={t('decisionEvaluation.progress')} />
      <dl className="decision-evaluation-metrics">
        <div><dt>{t('decisionEvaluation.correct')}</dt><dd>{job.summary.gate_raw_correct} / {job.completed}</dd></div>
        <div><dt>{t('decisionEvaluation.fallback')}</dt><dd>{job.completed === job.total ? job.summary.gate_ui_fallback : job.failures.filter(f => f.expected_ui && !f.passed && !f.error).length}</dd></div>
        <div><dt>{t('decisionEvaluation.falsePass')}</dt><dd>{job.summary.gate_non_ui_passed}</dd></div>
        <div><dt>{t('decisionEvaluation.errors')}</dt><dd>{job.summary.errors.length}</dd></div>
        <div><dt>{t('decisionEvaluation.gateP50')}</dt><dd>{job.summary.gate_http_ms ? `${Math.round(job.summary.gate_http_ms.p50)} ms` : '—'}</dd></div>
        <div><dt>{t('decisionEvaluation.gateP95')}</dt><dd>{job.summary.gate_http_ms ? `${Math.round(job.summary.gate_http_ms.p95)} ms` : '—'}</dd></div>
        {(['ui_full_plan', 'single_full_plan', 'multi_full_plan'] as const).map(key => {
          const score = job.summary[key]
          return score ? <div key={key}><dt>{t(`decisionEvaluation.${key}`)}</dt><dd>{score.correct} / {score.total}</dd></div> : null
        })}
        {job.summary.hierarchy_stages && (['count', 'category', 'command', 'option', 'end'] as const).map(key => {
          const score = job.summary.hierarchy_stages![key]
          return score ? <div key={key}><dt>{t(`decisionEvaluation.${key}`)}</dt><dd>{score.correct} / {score.total}</dd></div> : null
        })}
        {job.summary.wrong_ready_plans !== undefined && <div><dt>{t('decisionEvaluation.wrongPlan')}</dt><dd>{job.summary.wrong_ready_plans}</dd></div>}
        {job.summary.all_case_chain_ms && <>
          <div><dt>{t('decisionEvaluation.chainP50')}</dt><dd>{Math.round(job.summary.all_case_chain_ms.p50)} ms</dd></div>
          <div><dt>{t('decisionEvaluation.chainP95')}</dt><dd>{Math.round(job.summary.all_case_chain_ms.p95)} ms</dd></div>
        </>}
      </dl>
      {job.failures.length > 0 && <details><summary>{t('decisionEvaluation.details', { count: job.failures.length })}</summary><ul>
        {job.failures.map(f => <li key={f.id}><div className="decision-evaluation-case"><span>{f.text}</span>
          {f.expected_steps && <small>{t('decisionEvaluation.expected')}: {planText(f.expected_steps)}</small>}
          {f.recognized_steps && <small>{t('decisionEvaluation.recognized')}: {planText(f.recognized_steps)}</small>}
          {!!f.trace?.length && <details><summary>{t('decisionEvaluation.trace')}</summary>{f.trace.map((item, index) => <div key={index}>
            {item.slot + 1}. {t(`decisionEvaluation.${item.stage}`)} → {item.error ? t('decisionEvaluation.failed') : item.choice}
            {item.probability !== null ? ` · ${Math.round(item.probability * 100)}%` : ''}
          </div>)}</details>}
        </div><span>{t(f.error ? 'decisionEvaluation.failed' : !f.expected_ui ? f.passed ? 'decisionEvaluation.falsePass' : 'decisionEvaluation.misclassified' : !f.passed || (f.stop_reason && !['end', 'count_complete'].includes(f.stop_reason)) ? 'decisionEvaluation.fallback' : 'decisionEvaluation.planMismatch')}{f.probability !== null ? ` · ${t('decisionEvaluation.gate')} ${Math.round(f.probability * 100)}%` : ''}</span></li>)}
      </ul></details>}
      {job.error && <p role="alert" className="decision-error">{t('decisionEvaluation.failed')}</p>}
    </div>}
    {error && <p role="alert" className="decision-error decision-evaluation-result">{localizeErrorDisplay(error)}</p>}
  </section>
}
