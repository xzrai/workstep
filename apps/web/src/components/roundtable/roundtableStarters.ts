import type { IconName } from '../Icon'
import type { TKey } from '../../i18n'

const catalog = [
  { title: 'welcomePlan', icon: 'list-checks' },
  { title: 'welcomeCode', icon: 'code-xml' },
  { title: 'welcomeCompare', icon: 'git-fork' },
  { title: 'welcomeBacklog', icon: 'list-checks' },
  { title: 'welcomeInterview', icon: 'users' },
  { title: 'welcomeJourney', icon: 'users' },
  { title: 'welcomeAcceptance', icon: 'list-checks' },
  { title: 'welcomeCopy', icon: 'pencil' },
  { title: 'welcomeDebug', icon: 'code-xml' },
  { title: 'welcomeSpeed', icon: 'bar-chart' },
  { title: 'welcomeTests', icon: 'list-checks' },
  { title: 'welcomeReview', icon: 'code-xml' },
  { title: 'welcomeApi', icon: 'code-xml' },
  { title: 'welcomeRelease', icon: 'clipboard-list' },
  { title: 'welcomeHandover', icon: 'clipboard-list' },
  { title: 'welcomeRisk', icon: 'clipboard-list' },
  { title: 'welcomeMeeting', icon: 'users' },
  { title: 'welcomeRetro', icon: 'calendar' },
  { title: 'welcomeSchedule', icon: 'calendar' },
  { title: 'welcomeBudget', icon: 'bar-chart' },
  { title: 'welcomeMetrics', icon: 'bar-chart' },
  { title: 'welcomeSurvey', icon: 'list-checks' },
  { title: 'welcomeTrends', icon: 'bar-chart' },
  { title: 'welcomeCleanup', icon: 'bar-chart' },
  { title: 'welcomeCampaign', icon: 'calendar' },
  { title: 'welcomeEditorial', icon: 'pencil' },
  { title: 'welcomeNewsletter', icon: 'pencil' },
  { title: 'welcomeFaq', icon: 'clipboard-list' },
  { title: 'welcomeProposal', icon: 'pencil' },
  { title: 'welcomeDemo', icon: 'users' },
  { title: 'welcomeTraining', icon: 'users' },
  { title: 'welcomeLesson', icon: 'pencil' },
  { title: 'welcomeHiring', icon: 'users' },
] as const satisfies ReadonlyArray<{ title: string; icon: IconName }>

export function pickRoundtableStarters(random = Math.random) {
  const remaining = [...catalog]
  return Array.from({ length: 3 }, () => {
    const index = Math.floor(random() * remaining.length)
    const [starter] = remaining.splice(index, 1)
    return { ...starter, prompt: `roundtable.${starter.title}Prompt` as const satisfies TKey }
  })
}
