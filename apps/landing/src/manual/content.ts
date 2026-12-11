import { onboardingChapters } from './onboarding'
import { featureChapters } from './features'
import { translate, type Lang } from '../i18n'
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
// Prerendering and server-side consumers can read translations synchronously.
const serverLocales = import.meta.env.SSR
  ? import.meta.glob<ManualChapter[]>('./locales/*.json', { eager: true, import: 'default' })
  : {}
const localeUrls = import.meta.glob<string>('./locales/*.json', { eager: true, query: '?url', import: 'default' })
const loaded = new Map<Lang, ManualChapter[]>([['zh-CN', manualChapters]])
const pending = new Map<Lang, Promise<void>>()

export function hasManualChapters(lang: Lang) {
  return loaded.has(lang) || Boolean(serverLocales[`./locales/${lang}.json`])
}

export function getManualChapters(lang: Lang = 'zh-CN'): ManualChapter[] {
  const chapters = loaded.get(lang) ?? serverLocales[`./locales/${lang}.json`]
  if (!chapters) throw new Error(`Manual language has not loaded: ${lang}`)
  return chapters
}

async function readLocale(url: string): Promise<ManualChapter[]> {
  if (location.protocol === 'file:') {
    // Browsers allow classic sibling scripts on disk but block file:// fetch.
    return new Promise((resolve, reject) => {
      const script = document.createElement('script') as HTMLScriptElement & { chapters?: ManualChapter[] }
      script.src = new URL('./assets/' + url.split('/').pop() + '.js', document.baseURI).href
      script.onload = () => {
        script.remove()
        if (script.chapters) resolve(script.chapters)
        else reject(new Error('Missing offline manual data'))
      }
      script.onerror = () => { script.remove(); reject(new Error('Offline manual unavailable')) }
      document.head.append(script)
    })
  }
  const response = await fetch(url)
  if (!response.ok) throw new Error(`Manual request failed: ${response.status}`)
  return response.json()
}

export function loadManualChapters(lang: Lang): Promise<void> {
  if (hasManualChapters(lang)) return Promise.resolve()
  const existing = pending.get(lang)
  if (existing) return existing
  const request = readLocale(localeUrls[`./locales/${lang}.json`])
    .then(chapters => { loaded.set(lang, chapters) })
    .finally(() => { pending.delete(lang) })
  pending.set(lang, request)
  return request
}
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
