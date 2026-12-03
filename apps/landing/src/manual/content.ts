import { onboardingChapters } from './onboarding'
import { featureChapters } from './features'
import { translate, type Lang } from '../i18n'
import zhTW from './locales/zh-TW.json'
import enUS from './locales/en-US.json'
import jaJP from './locales/ja-JP.json'
import koKR from './locales/ko-KR.json'
import frFR from './locales/fr-FR.json'
import deDE from './locales/de-DE.json'
import itIT from './locales/it-IT.json'
import nlNL from './locales/nl-NL.json'
import ruRU from './locales/ru-RU.json'
import plPL from './locales/pl-PL.json'
import trTR from './locales/tr-TR.json'
import hiIN from './locales/hi-IN.json'
import idID from './locales/id-ID.json'
import viVN from './locales/vi-VN.json'
import ar from './locales/ar.json'
import esES from './locales/es-ES.json'
import ptBR from './locales/pt-BR.json'
import svSE from './locales/sv-SE.json'
import daDK from './locales/da-DK.json'
import nbNO from './locales/nb-NO.json'
import fiFI from './locales/fi-FI.json'
import csCZ from './locales/cs-CZ.json'
import elGR from './locales/el-GR.json'
import heIL from './locales/he-IL.json'
import thTH from './locales/th-TH.json'
export interface ManualImage { id: string; alt: string; caption: string }
export type ManualScreenshot = ManualImage
export interface ManualSection {
  title: string
  steps: string[]
  tips?: string[]
  screenshot?: ManualImage
  illustration?: ManualImage
}
export interface ManualChapter { id: string; title: string; summary: string; sections: ManualSection[] }
export const manualChapters: ManualChapter[] = [...onboardingChapters, ...featureChapters]
const localizedChapters: Record<Lang, ManualChapter[]> = {
  'zh-CN': manualChapters,
  'zh-TW': zhTW,
  'en-US': enUS,
  'ja-JP': jaJP,
  'ko-KR': koKR,
  'fr-FR': frFR,
  'de-DE': deDE,
  'it-IT': itIT,
  'nl-NL': nlNL,
  'ru-RU': ruRU,
  'pl-PL': plPL,
  'tr-TR': trTR,
  'hi-IN': hiIN,
  'id-ID': idID,
  'vi-VN': viVN,
  'th-TH': thTH,
  'es-ES': esES,
  'pt-BR': ptBR,
  'sv-SE': svSE,
  'da-DK': daDK,
  'nb-NO': nbNO,
  'fi-FI': fiFI,
  'cs-CZ': csCZ,
  'el-GR': elGR,
  'he-IL': heIL,
  'ar': ar,
}
export function getManualChapters(lang: Lang = 'zh-CN') { return localizedChapters[lang] }
export const manualGroups = [
  { id: 'getting-started', title: '快速入门', chapterIds: onboardingChapters.map(chapter => chapter.id) },
  { id: 'automation', title: '流程与自动化', chapterIds: ['workflow', 'templates-ai-flow', 'workflow-hooks', 'quick-actions', 'schedules'] },
  { id: 'delivery', title: '任务与交付', chapterIds: ['tasks', 'execution', 'results', 'git'] },
  { id: 'personalization', title: '对话与个性化', chapterIds: ['chat-skills', 'digital-person', 'custom-engines', 'appearance'] },
  { id: 'collaboration', title: '共享与协作', chapterIds: ['sharing-remote', 'gateway-workspace', 'bots', 'project-audit'] },
  { id: 'help', title: '设置与帮助', chapterIds: ['sandbox', 'settings-troubleshooting', 'faq'] },
]
export function getManualGroups(query = '', lang: Lang = 'zh-CN') {
  const normalized = query.trim().toLocaleLowerCase(lang)
  const chapters = getManualChapters(lang)
  return manualGroups.map(group => ({
    ...group,
    title: translate(lang, `manual.groups.${group.id}`),
    chapters: group.chapterIds.flatMap(id => {
      const chapter = chapters.find(chapter => chapter.id === id)
      return chapter && (!normalized || JSON.stringify(chapter).toLocaleLowerCase(lang).includes(normalized) || translate(lang, `manual.groups.${group.id}`).toLocaleLowerCase(lang).includes(normalized)) ? [chapter] : []
    }),
  })).filter(group => group.chapters.length > 0)
}
export function isManualHash(hash: string) { return hash === '#docs' || hash.startsWith('#docs/') }
export function getManualChapterId(hash: string) {
  const id = hash.slice('#docs/'.length)
  return manualChapters.find(c => c.id === id)?.id ?? manualChapters[0].id
}
export const screenshotAssets = import.meta.glob('./screenshots/*.jpg', { eager: true, query: '?url', import: 'default' }) as Record<string, string>
export function screenshotUrl(id: string) { return screenshotAssets[`./screenshots/${id}.jpg`] }
const illustrations = import.meta.glob('./illustrations/*.png', { eager: true, query: '?url', import: 'default' }) as Record<string, string>
export function illustrationUrl(id: string) { return illustrations[`./illustrations/${id}.png`] }
