import { useRef, useState } from 'react'
import { roundtableApi } from '../../api/roundtable'
import { ApiError } from '../../api/transport'
import { useGatewayProjectPermissions } from '../../hooks/useGatewayProjectPermissions'
import { localizeErrorDisplay, useI18n, type TKey } from '../../i18n'
import { randomUuid } from '../../utils/uuid'
import Button from '../Button'
import ConfirmDialog from '../ConfirmDialog'
import Icon from '../Icon'
import RoleAssetPicker from '../role-center/RoleAssetPicker'

export default function RoundtableTeamImport({ projectId, sessionId, disabled = false, onImported }: {
  projectId: string
  sessionId: string
  disabled?: boolean
  onImported: () => void | Promise<void>
}) {
  const { t } = useI18n()
  const { bound } = useGatewayProjectPermissions(projectId)
  const [open, setOpen] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const pending = useRef(false)
  const [request, setRequest] = useState<{
    projectId: string; sessionId: string; content: string; target_agent_id: string; key: string
  } | null>(null)
  const modelRequest = request?.projectId === projectId && request.sessionId === sessionId ? request : null
  if (bound) return null
  return <>
    <Button size="sm" variant="ghost" disabled={disabled || saving} onClick={() => { setError(''); setOpen(true) }}>
      <Icon name="users" />{t('roundtable.importTeam')}
    </Button>
    {open && <RoleAssetPicker teamsOnly binding={null} busy={saving} error={error}
      confirmText={t('roundtable.importTeam')} onClose={() => { if (!pending.current) setOpen(false) }}
      onSelect={async reference => {
        if (reference.kind !== 'team' || pending.current || disabled) return false
        pending.current = true
        setSaving(true); setError('')
        try {
          const snapshot = await roundtableApi.importTeam(sessionId, projectId, reference.id)
          await onImported()
          setOpen(false)
          const host = snapshot.members.find(member => member.role === 'host' && member.enabled !== false)
          if (host) {
            const members = snapshot.members.filter(member => snapshot.created_member_ids.includes(member.id))
              .map(member => member.name).join(', ')
            setRequest({ projectId, sessionId, content: t('roundtable.importTeamModelRequest', { members }), target_agent_id: host.id, key: randomUuid() })
          }
          return true
        } catch (reason) {
          const raw = reason instanceof ApiError ? reason.rawMessage : ''
          const errors: Record<string, TKey> = {
            'Roundtable expert team already imported': 'roundtable.teamAlreadyImported',
            'Roundtable member name already exists': 'roundtable.duplicateMemberName',
            'Roundtable member limit reached': 'roundtable.memberLimitReached',
            'Roundtable expert team member name exceeds 40 characters': 'roundtable.roleNameTooLong',
            'Roundtable expert team member prompt exceeds 200000 characters': 'roundtable.teamPromptTooLong',
          }
          setError(errors[raw] ? t(errors[raw]) : reason instanceof Error ? reason.message : t('roundtable.actionFailed'))
          return false
        } finally {
          pending.current = false
          setSaving(false)
        }
      }} />}
    {modelRequest && <ConfirmDialog open title={t('roundtable.configureTeamModels')}
      message={t('roundtable.configureTeamModelsQuestion')} confirmText={t('roundtable.configureTeamModels')}
      cancelText={t('roundtable.skipTeamModelConfiguration')} loading={saving}
      onCancel={() => { if (!pending.current) setRequest(null) }}
      onConfirm={async () => {
        if (pending.current) return
        pending.current = true
        setSaving(true); setError('')
        try {
          await roundtableApi.send(sessionId, projectId, {
            content: modelRequest.content, target_agent_id: modelRequest.target_agent_id, immediate: true,
          }, modelRequest.key)
          await onImported()
          setRequest(null)
        } catch (reason) {
          setError(reason instanceof Error ? reason.message : t('roundtable.actionFailed'))
        } finally {
          pending.current = false
          setSaving(false)
        }
      }}>
      {error && <p role="alert" className="roundtable-member-error">{localizeErrorDisplay(error)}</p>}
    </ConfirmDialog>}
  </>
}
