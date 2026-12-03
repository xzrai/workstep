import { useState } from 'react'
import { useI18n } from '../../i18n'
import { useGatewayProjectPermissions } from '../../hooks/useGatewayProjectPermissions'
import Button from '../Button'
import RoleAssetPicker from '../role-center/RoleAssetPicker'

type RoleDraft = { name: string; prompt: string }

export default function RoundtableRoleLoader({ value, onChange, disabled, rename = true }: {
  value: RoleDraft
  onChange: (value: RoleDraft) => void
  disabled: boolean
  rename?: boolean
}) {
  const { t } = useI18n()
  const { bound } = useGatewayProjectPermissions()
  const [open, setOpen] = useState(false)
  const [beforeLoad, setBeforeLoad] = useState<RoleDraft | null>(null)
  const [error, setError] = useState('')
  if (bound) return null
  return <>
    <div className="roundtable-role-loader">
      <Button size="sm" disabled={disabled} onClick={() => { setError(''); setOpen(true) }}>{t('roundtable.loadRole')}</Button>
      {beforeLoad && <Button size="sm" disabled={disabled} onClick={() => { onChange(beforeLoad); setBeforeLoad(null) }}>{t('roundtable.restoreBeforeLoad')}</Button>}
    </div>
    {open && <RoleAssetPicker binding={null} rolesOnly busy={disabled} error={error} zIndex={2100}
      confirmText={t('roundtable.loadRole')} onClose={() => setOpen(false)} onSelect={async (_reference, role) => {
        if (!role || disabled) return false
        if (rename && role.name.length > 40) { setError(t('roundtable.roleNameTooLong')); return false }
        setBeforeLoad(current => current || { ...value })
        onChange({ name: rename ? role.name : value.name, prompt: role.prompt })
        setOpen(false)
        return true
      }} />}
  </>
}
