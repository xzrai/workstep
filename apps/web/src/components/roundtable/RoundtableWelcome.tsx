import { useState } from 'react'
import { pickRoundtableStarters } from './roundtableStarters'
import { useI18n } from '../../i18n'
import Button from '../Button'
import Icon from '../Icon'
import './RoundtableWelcome.css'

const illustration = new URL('./roundtable-welcome.webp', import.meta.url).href
export default function RoundtableWelcome({ disabled, onPick }: {
  disabled: boolean
  onPick: (prompt: string) => void
}) {
  const { t } = useI18n()
  const [starters] = useState(() => pickRoundtableStarters())
  return <div className="roundtable-welcome">
    <div className="roundtable-welcome-layout">
      <div className="roundtable-welcome-copy">
        <header className="roundtable-welcome-heading">
          <h2>{t('roundtable.welcomeTitle')}</h2>
          <p>{t('roundtable.welcomeDescription')}</p>
        </header>
        <ul className="roundtable-welcome-starters">
          {starters.map(({ title, prompt, icon }) => <li key={title}>
            <Button type="button" className="roundtable-welcome-starter" size="sm" disabled={disabled}
              onClick={() => onPick(t(prompt))}>
              <Icon name={icon} size={14} />
              <span>{t(`roundtable.${title}`)}</span>
              <Icon name="chevron-right" size={14} className="roundtable-welcome-chevron" />
            </Button>
          </li>)}
        </ul>
      </div>
      <img className="roundtable-welcome-art" src={illustration} alt="" width={1200} height={800} />
    </div>
  </div>
}
