import { useRef, useState, type ReactNode } from 'react'
import type { EngineInfo } from '../api/client'
import Button from './Button'
import ConfirmDialog from './ConfirmDialog'
import EngineAvatar from './EngineAvatar'
import Icon from './Icon'
import { useOverlay } from '../hooks/useOverlay'
import { useI18n } from '../i18n'
import { engineLabel } from '../engineMeta'
import './EngineConfigDialog.css'

interface Props {
  engine: EngineInfo
  /** Unsaved changes in the embedded config form; guards every close path. */
  dirty: boolean
  saving?: boolean
  saveDisabled?: boolean
  /** Extra actions rendered next to cancel/save in the footer row. */
  actionsSlot?: ReactNode
  onSave: () => void
  onClose: () => void
  children: ReactNode
}

/**
 * Engine configuration dialog: centered modal on desktop, bottom drawer at
 * narrow widths. The panel owns the form state; this shell only handles the
 * frame, the unsaved-changes guard and the save/close footer.
 */
export default function EngineConfigDialog({ engine, dirty, saving = false, saveDisabled = false, actionsSlot, onSave, onClose, children }: Props) {
  const { t } = useI18n()
  const dialogRef = useRef<HTMLDivElement>(null)
  const [guardOpen, setGuardOpen] = useState(false)
  const name = engine.name || engineLabel(engine.id, t)
  const version = engine.version?.split(/\r?\n/, 1)[0]?.trim() || ''

  const requestClose = () => {
    if (dirty && !saving) setGuardOpen(true)
    else onClose()
  }
  useOverlay(true, requestClose, dialogRef, false)

  return (
    <div className="engine-config-dialog-backdrop" onClick={requestClose}>
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="engine-config-dialog-title"
        tabIndex={-1}
        className="engine-config-dialog"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="engine-config-dialog-head">
          <EngineAvatar id={engine.id} mode={engine.mode} icon={engine.icon} />
          <span className="engine-config-dialog-name" id="engine-config-dialog-title">{name}</span>
          <span className="engine-config-dialog-meta">{engine.installed && version ? `v${version}` : t('engine.notInstalled')}</span>
          <Button variant="icon" className="engine-config-dialog-close" aria-label={t('common.close')} onClick={requestClose}>
            <Icon name="x" size={16} />
          </Button>
        </div>
        <div className="engine-config-dialog-body">{children}</div>
        <div className="engine-config-dialog-foot">
          <span className={`engine-config-dialog-state${dirty ? '' : ' saved'}`}>
            <span className="engine-config-dialog-dot" />
            {dirty ? t('settings.unsavedChanges', { name }) : t('settings.savedState')}
          </span>
          <div className="engine-config-dialog-actions">
            {actionsSlot}
            <Button variant="ghost" onClick={requestClose}>{t('common.cancel')}</Button>
            <Button variant="primary" disabled={saveDisabled} loading={saving} onClick={onSave}>
              {t('engineForm.saveConfig')}
            </Button>
          </div>
        </div>
      </div>
      <ConfirmDialog
        open={guardOpen}
        title={t('settings.discardChangesTitle')}
        message={t('settings.discardChangesMessage', { name })}
        confirmText={t('settings.discardChangesConfirm')}
        danger
        onConfirm={() => { setGuardOpen(false); onClose() }}
        onCancel={() => setGuardOpen(false)}
      />
    </div>
  )
}