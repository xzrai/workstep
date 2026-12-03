import { useI18n } from '../../i18n'
import Button from '../Button'
import Icon from '../Icon'
import './RoundtableWelcome.css'

const illustration = new URL('./roundtable-welcome.webp', import.meta.url).href
const starters = [
  { title: 'welcomePlan', prompt: 'welcomePlanPrompt', icon: 'list-checks' },
  { title: 'welcomeCode', prompt: 'welcomeCodePrompt', icon: 'code-xml' },
  { title: 'welcomeCompare', prompt: 'welcomeComparePrompt', icon: 'git-fork' },
] as const

export default function RoundtableWelcome({ disabled, onPick }: {
  disabled: boolean
  onPick: (prompt: string) => void
}) {
  const { t } = useI18n()
  return <div className="roundtable-welcome">
    <div className="roundtable-welcome-layout">
      <div className="roundtable-welcome-copy">
        <h2>{t('roundtable.welcomeTitle')}</h2>
        <p>{t('roundtable.welcomeDescription')}</p>
        <ul className="roundtable-welcome-starters">
          {starters.map(({ title, prompt, icon }) => <li key={title}>
            <Button type="button" className="roundtable-welcome-starter" size="sm" disabled={disabled}
              onClick={() => onPick(t(`roundtable.${prompt}`))}>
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
