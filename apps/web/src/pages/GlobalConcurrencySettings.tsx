import SettingsHelpButton from '../components/SettingsHelpButton'
import { useEffect, useState } from 'react'
import { assistantApi } from '../api/client'
import Button from '../components/Button'
import ConcurrencyLimitInput from '../components/ConcurrencyLimitInput'
import Input from '../components/Input'
import { useI18n, localizeErrorDisplay } from '../i18n'
import './GlobalConcurrencySettings.css'

function parseLimit(value: string): number | null {
  return /^\d+$/.test(value) ? Number(value) : null
}

export default function GlobalConcurrencySettings() {
  const { t } = useI18n()
  const [maxTasks, setMaxTasks] = useState('0')
  const [retryMinutes, setRetryMinutes] = useState('5')
  const [maxChats, setMaxChats] = useState('0')
  const [autoResume, setAutoResume] = useState(false)
  const [scheduleExempt, setScheduleExempt] = useState(false)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(false)

  useEffect(() => {
    let active = true
    assistantApi.concurrencyConfig()
      .then((config) => {
        if (!active) return
        setMaxTasks(String(config.max_tasks))
        setRetryMinutes(String(config.task_retry_interval_minutes ?? 5))
        setMaxChats(String(config.max_chats))
        setScheduleExempt(config.schedule_exempt)
        setAutoResume(config.auto_resume_interrupted_chats ?? false)
      })
      .catch((reason) => {
        if (active) setError(reason instanceof Error ? reason.message : t('projectSettings.loadFailed'))
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => { active = false }
  }, [t])

  const taskLimit = parseLimit(maxTasks)
  const chatLimit = parseLimit(maxChats)
  const retryInterval = parseLimit(retryMinutes)
  const invalidRetry = retryInterval === null || !Number.isSafeInteger(retryInterval) || retryInterval > 10080
  const invalid = taskLimit === null || chatLimit === null
    || invalidRetry
    || (maxTasks !== '0' && taskLimit < 1)
    || (maxChats !== '0' && chatLimit < 1)

  const save = async () => {
    if (invalid || saving) return
    setSaving(true)
    setError('')
    setSaved(false)
    try {
      const config = await assistantApi.setConcurrencyConfig({
        max_tasks: taskLimit,
        max_chats: chatLimit,
        schedule_exempt: scheduleExempt,
        task_retry_interval_minutes: retryInterval!,
        auto_resume_interrupted_chats: autoResume,
      })
      setMaxTasks(String(config.max_tasks))
      setRetryMinutes(String(config.task_retry_interval_minutes ?? 5))
      setMaxChats(String(config.max_chats))
      setScheduleExempt(config.schedule_exempt)
      setAutoResume(config.auto_resume_interrupted_chats ?? false)
      setSaved(true)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : t('projectSettings.saveFailed'))
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="global-concurrency-settings">
      <h1>
        {t('projectSettings.concurrency.title')}
      <SettingsHelpButton section="concurrency" /></h1>
      <p className="global-concurrency-intro">
        {t('projectSettings.concurrency.hint')}
      </p>

      {loading ? (
        <div className="global-concurrency-loading">{t('common.loading')}</div>
      ) : (
        <div className="global-concurrency-form">
          <div className="global-concurrency-limits">
            <div className="global-concurrency-task-fields">
              <label className="global-concurrency-field" htmlFor="global-max-tasks">
                <span className="global-concurrency-label">
                  {t('projectSettings.concurrency.maxTasks')}
                </span>
                <ConcurrencyLimitInput
                  id="global-max-tasks"
                  value={maxTasks}
                  unlimitedLabel={t('projectSettings.concurrency.unlimited')}
                  onValueChange={(value) => { setMaxTasks(value); setSaved(false) }}
                />
              </label>
              <label className="global-concurrency-retry-field" htmlFor="global-task-retry-interval">
                <span>{t('projectSettings.concurrency.taskRetryInterval')}</span>
                <Input id="global-task-retry-interval" type="number" min={0} max={10080} step={1}
                  value={retryMinutes} aria-describedby="global-task-retry-hint"
                  onChange={(event) => { setRetryMinutes(event.target.value); setSaved(false) }} />
                <small id="global-task-retry-hint">{t('projectSettings.concurrency.taskRetryHint')}</small>
              </label>
            </div>
            <label className="global-concurrency-field" htmlFor="global-max-chats">
              <span className="global-concurrency-label">
                {t('projectSettings.concurrency.maxChats')}
              </span>
              <ConcurrencyLimitInput
                id="global-max-chats"
                value={maxChats}
                unlimitedLabel={t('projectSettings.concurrency.unlimited')}
                onValueChange={(value) => { setMaxChats(value); setSaved(false) }}
              />
            </label>
          </div>
          <label
            htmlFor="global-schedule-exempt"
            className="global-concurrency-schedule-field"
          >
            <Input
              id="global-schedule-exempt"
              type="checkbox"
              checked={scheduleExempt}
              onChange={(event) => { setScheduleExempt(event.target.checked); setSaved(false) }}
            />
            <span>
              <span className="global-concurrency-label">
                {t('projectSettings.concurrency.scheduleExempt')}
              </span>
              <span className="global-concurrency-schedule-hint">
                {t('projectSettings.concurrency.scheduleExemptHint')}
              </span>
            </span>
          </label>
          <label className="global-concurrency-resume-field" htmlFor="global-chat-auto-resume">
            <Input id="global-chat-auto-resume" type="checkbox" checked={autoResume}
              aria-describedby="global-chat-auto-resume-hint"
              onChange={event => { setAutoResume(event.target.checked); setSaved(false) }} />
            <span>
              <span className="global-concurrency-resume-title">{t('projectSettings.concurrency.autoResumeChats')}</span>
              <small id="global-chat-auto-resume-hint">{t('projectSettings.concurrency.autoResumeChatsHint')}</small>
            </span>
          </label>
          {invalid && (
            <div role="alert" className="global-concurrency-error">
              {t(invalidRetry ? 'projectSettings.concurrency.taskRetryInvalid' : 'projectSettings.concurrency.positiveInteger')}
            </div>
          )}
          {error && <div role="alert" className="global-concurrency-error">{localizeErrorDisplay(error)}</div>}
          <div className="global-concurrency-actions">
            <Button variant="primary" loading={saving} disabled={invalid || saving} onClick={() => void save()}>
              {t('common.save')}
            </Button>
            {saved && (
              <span role="status" className="global-concurrency-saved">
                {t('projectSettings.concurrency.saved')}
              </span>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
