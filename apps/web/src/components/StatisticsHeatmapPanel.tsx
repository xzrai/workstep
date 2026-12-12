import { useEffect, useMemo, useState } from 'react'
import { ActivityHeatmap, activityDateRange, type ActivityDay } from '@workstep/gateway-ui/ActivityHeatmap'
import { statisticsApi, type QuotaUsageDay } from '../api/client'
import { useI18n, type TKey } from '../i18n'


type QuotaUnit = 'percent_points_used' | 'credits_used' | 'amount_used'

const UNITS: { key: QuotaUnit; label: TKey }[] = [
  { key: 'percent_points_used', label: 'statistics.quotaPercentPoints' },
  { key: 'credits_used', label: 'statistics.quotaCreditsUsed' },
  { key: 'amount_used', label: 'statistics.quotaAmountUsed' },
]

/** Consumption figures are small and precise; the dashboard's compact formatter
    rounds 12.5 credits to 13, which would misreport what an account spent. */
function amount(value: number, locale: string) {
  return new Intl.NumberFormat(locale, { maximumFractionDigits: 2 }).format(value)
}


export type QuotaUsageDetailRow = { day: string; row: QuotaUsageRow }

export type QuotaUsageRow = QuotaUsageDay['providers'][number]


/** Per-provider breakdown under the quota calendar. All three units are shown
    side by side and never totalled. */
export function QuotaUsageDetail({ rows }: { rows: QuotaUsageDetailRow[] }) {
  const { t, locale } = useI18n()
  if (!rows.length) return <p className="statistics-empty-note">{t('statistics.quotaEmpty')}</p>
  return (
    <div className="statistics-quota-detail">
      <table className="statistics-table"><thead><tr>
        <th>{t('statistics.quotaDay')}</th><th>{t('statistics.quotaProvider')}</th>
        <th>{t('statistics.quotaPercentPoints')}</th><th>{t('statistics.quotaCreditsUsed')}</th>
        <th>{t('statistics.quotaAmountUsed')}</th><th>{t('statistics.quotaSamples')}</th>
      </tr></thead><tbody>{rows.map(({ day, row }) => (
        <tr key={`${day}:${row.provider_id}:${row.engine}`}>
          <td>{day}</td>
          <td className="statistics-name-cell">{row.name}</td>
          <td>{row.percent_points_used === null ? '—' : amount(row.percent_points_used, locale)}</td>
          <td>{row.credits_used === null ? '—'
            : `${amount(row.credits_used, locale)}${row.credit_unit ? ` ${row.credit_unit}` : ''}`}</td>
          <td>{row.amount_used === null ? '—'
            : `${amount(row.amount_used, locale)}${row.amount_unit ? ` ${row.amount_unit}` : ''}`}</td>
          <td>{row.sample_count.toLocaleString(locale)}</td>
        </tr>
      ))}</tbody></table>
    </div>
  )
}


/** Daily activity heatmap with a switchable display layer.

    Flipping to quota re-colours the same calendar by that day's consumption.
    Percent points, credits and absolute limits are three units that cannot be
    added together, so the quota layer visualises one unit at a time; the
    per-provider breakdown below always lists all three side by side. */
export default function StatisticsHeatmapPanel({ activity, period, range, start, end, quotaAvailable = true }: {
  activity: ActivityDay[]
  period: { start: string; end: string; timezone: string }
  range: string
  start?: string
  end?: string
  /** Account quota is host-level, so the quota layer is only meaningful on the
   *  all-projects view. Drilling into a project would otherwise show host-wide
   *  consumption beside project-scoped figures. */
  quotaAvailable?: boolean
}) {
  const { t, locale } = useI18n()
  const [metric, setMetric] = useState<'activity' | 'quota'>('activity')
  const [days, setDays] = useState<QuotaUsageDay[] | null>(null)
  const [unit, setUnit] = useState<QuotaUnit>('percent_points_used')

  useEffect(() => {
    if (metric !== 'quota') return
    let current = true
    // `custom` ranges are only valid with explicit bounds; without them the
    // daemon would reject the request and this panel would look empty.
    statisticsApi.quotaUsage({
      range, start: range === 'custom' ? start : undefined, end: range === 'custom' ? end : undefined,
      timezone: period.timezone,
    }).then((report) => {
      if (current) setDays(report.days ?? [])
    }).catch(() => {
      if (current) setDays([])
    })
    return () => { current = false }
  }, [metric, range, start, end, period.timezone])

  const calendar = activityDateRange(period.start, period.end, period.timezone)

  // Only offer units the data actually carries, and never fall back to one that
  // would render an empty calendar.
  const availableUnits = useMemo(() => {
    if (!days) return []
    return UNITS.filter(({ key }) => days.some(day => day.providers.some(row => row[key] !== null)))
  }, [days])

  useEffect(() => {
    if (availableUnits.length && !availableUnits.some(option => option.key === unit)) {
      setUnit(availableUnits[0].key)
    }
  }, [availableUnits, unit])

  const quotaRows = useMemo<ActivityDay[]>(() => (days ?? [])
    .map(day => ({
      date: day.day,
      count: day.providers.reduce((sum, row) => sum + (row[unit] ?? 0), 0),
      tokens: null,
    }))
    .filter(row => row.count > 0), [days, unit])

  const unitLabel = (key: QuotaUnit) => t(UNITS.find(option => option.key === key)!.label)
  const detailRows = useMemo(() => (days ?? []).flatMap(day =>
    day.providers.map(row => ({ day: day.day, row }))), [days])

  return (
    <section className="statistics-panel statistics-heatmap-panel">
      <div className="statistics-panel-title-row">
        <div className="system-segmented" role="tablist" aria-label={t('statistics.heatmapMetric')}>
          {([['activity', t('statistics.activityTitle')], ['quota', t('statistics.quotaBreakdown')]] as const)
            .filter(([key]) => quotaAvailable || key === 'activity')
            .map(([key, label]) => (
            <button key={key} type="button" role="tab" aria-selected={metric === key} tabIndex={metric === key ? 0 : -1}
              onClick={() => setMetric(key)}>{label}</button>
          ))}
        </div>
        {metric === 'quota' && availableUnits.length > 1 && (
          <div className="system-segmented" role="group" aria-label={t('statistics.quotaUnit')}>
            {availableUnits.map(option => (
              <button key={option.key} type="button" aria-pressed={unit === option.key}
                onClick={() => setUnit(option.key)}>{unitLabel(option.key)}</button>
            ))}
          </div>
        )}
      </div>

      {metric === 'activity' ? (
        <ActivityHeatmap rows={activity} {...calendar} locale={locale} labels={{
          title: t('statistics.activityTitle'), previous: t('statistics.activityPrevious'),
          next: t('statistics.activityNext'), less: t('statistics.activityLess'),
          more: t('statistics.activityMore'), outside: t('statistics.activityOutside'),
          unknown: t('statistics.activityUnknown'), calls: t('statistics.activityCalls'),
          days: t('statistics.activityDays'), hint: t('statistics.activityHint'),
        }} />
      ) : (
        <>
          <ActivityHeatmap rows={quotaRows} {...calendar} locale={locale} showTokens={false} labels={{
            title: t('statistics.quotaHeatmapTitle'), previous: t('statistics.activityPrevious'),
            next: t('statistics.activityNext'), less: t('statistics.activityLess'),
            more: t('statistics.activityMore'), outside: t('statistics.activityOutside'),
            unknown: t('statistics.activityUnknown'), calls: unitLabel(unit),
            days: t('statistics.quotaActiveDays'), hint: t('statistics.quotaHeatmapHint'),
          }} />
          <QuotaUsageDetail rows={detailRows} />
        </>
      )}
    </section>
  )
}