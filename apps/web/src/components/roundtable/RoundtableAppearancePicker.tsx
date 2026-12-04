import { useState, type CSSProperties } from 'react'
import ConfirmDialog from '../ConfirmDialog'
import Icon from '../Icon'
import Button from '../Button'
import { useI18n } from '../../i18n'
import { avatarColors, avatarShapes, randomAppearance, type MemberAppearance } from './roundtableAvatars'
import RoundtableShapeAvatar from './RoundtableShapeAvatar'
import './RoundtableAppearancePicker.css'
export default function RoundtableAppearancePicker({ value, onChange, disabled }: {
  value: MemberAppearance; onChange: (value: MemberAppearance) => void; disabled?: boolean
}) {
  const { t } = useI18n()
  const [open, setOpen] = useState(false)
  return <>
    <button type="button" className="roundtable-appearance-trigger" disabled={disabled}
      aria-haspopup="dialog" aria-expanded={open} onClick={() => setOpen(true)}>
      <span className="roundtable-appearance-thumbnail"><RoundtableShapeAvatar appearance={value} ambient motionSeed="appearance-preview" /></span>
      <span>{t('roundtable.changeAvatar')}</span><Icon name="chevron-right" size={16} />
    </button>
    {open && <ConfirmDialog open title={t('roundtable.changeAvatar')} width={360} zIndex={2100}
      className="roundtable-appearance-dialog" hideFooter showClose
 onConfirm={() => setOpen(false)} onCancel={() => setOpen(false)}>
    <div className="roundtable-appearance-picker">
    <div className="roundtable-appearance-preview-row">
      <div className="roundtable-appearance-preview"><RoundtableShapeAvatar appearance={value} ambient motionSeed="appearance-preview" /></div>
      <Button className="roundtable-appearance-random" size="sm" disabled={disabled} onClick={() => onChange(randomAppearance())}>{t('roundtable.randomAvatar')}</Button>
    </div>
    <fieldset disabled={disabled}><legend>{t('roundtable.avatarShape')}</legend>
      <div className="roundtable-shape-options">{avatarShapes.map(shape => <button type="button" key={shape.id}
        title={shape.label} aria-label={shape.label} aria-pressed={value.avatar_shape === shape.id}
        onClick={() => onChange({ ...value, avatar_shape: shape.id })}>
        <RoundtableShapeAvatar appearance={{ ...value, avatar_shape: shape.id }} ambient motionSeed={shape.id} />
      </button>)}</div>
    </fieldset>
    <fieldset disabled={disabled}><legend>{t('roundtable.avatarColor')}</legend>
      <div className="roundtable-color-options">{avatarColors.map(color => <button type="button" key={color.id}
        title={color.label} aria-label={color.label} aria-pressed={value.avatar_color === color.id}
        style={{ '--avatar-swatch': color.value } as CSSProperties}
        onClick={() => onChange({ ...value, avatar_color: color.id })}>
        <span>{value.avatar_color === color.id ? '✓' : ''}</span>
      </button>)}</div>
    </fieldset>
  </div>
    </ConfirmDialog>}
  </>
}
