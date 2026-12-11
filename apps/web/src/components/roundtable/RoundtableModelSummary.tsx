import { engineLabel } from '../../engineMeta'
import { useI18n } from '../../i18n'

export default function RoundtableModelSummary({ engine, model }: { engine?: string; model?: string | null }) {
  const { t } = useI18n()
  const summary = `${engineLabel(engine || 'tau', t)} · ${model || t('chatInput.defaultModel')}`
  return <span className="roundtable-member-model-summary" title={summary}>{summary}</span>
}
