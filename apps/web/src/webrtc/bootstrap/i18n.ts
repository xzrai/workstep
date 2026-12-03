export const BOOTSTRAP_LOCALES = ['zh-CN', 'en-US', 'zh-TW', 'ja-JP', 'fr-FR', 'de-DE', 'ar'] as const

export type BootstrapLocale = typeof BOOTSTRAP_LOCALES[number]

function isBootstrapLocale(value: unknown): value is BootstrapLocale {
  return typeof value === 'string' && (BOOTSTRAP_LOCALES as readonly string[]).includes(value)
}

export function resolveBootstrapLocale(options?: {
  storage?: Pick<Storage, 'getItem'> | null
  navigatorLanguage?: string | null
}): BootstrapLocale {
  const storage = options && 'storage' in options
    ? options.storage
    : (typeof localStorage !== 'undefined' ? localStorage : null)
  if (storage) {
    try {
      const raw = storage.getItem('workstep.locale')
      if (raw) {
        const state = JSON.parse(raw)?.state
        if (isBootstrapLocale(state?.locale)) return state.locale
        const fallback = state?.language?.manifest?.fallback_locale
        if (isBootstrapLocale(fallback)) return fallback
      }
    } catch {
      // Ignore corrupt or inaccessible storage.
    }
  }
  const language = options && 'navigatorLanguage' in options
    ? options.navigatorLanguage
    : (typeof navigator !== 'undefined' && typeof navigator.language === 'string' ? navigator.language : null)
  if (typeof language === 'string' && language.trim()) {
    const lang = language.toLowerCase()
    if (lang.startsWith('zh')) return /zh-(tw|hk|mo)/.test(lang) ? 'zh-TW' : 'zh-CN'
    if (lang.startsWith('ja')) return 'ja-JP'
    if (lang.startsWith('fr')) return 'fr-FR'
    if (lang.startsWith('de')) return 'de-DE'
    if (lang.startsWith('ar')) return 'ar'
    return 'en-US'
  }
  return 'zh-CN'
}

export function applyDocumentLocale(
  locale: BootstrapLocale,
  doc: Document | undefined = typeof document !== 'undefined' ? document : undefined,
): void {
  if (!doc?.documentElement) return
  doc.documentElement.lang = locale
  doc.documentElement.dir = locale === 'ar' ? 'rtl' : 'ltr'
}

export function selectBootstrapMessages<T>(
  catalog: Record<BootstrapLocale, T>,
  options?: { storage?: Pick<Storage, 'getItem'> | null; navigatorLanguage?: string | null; doc?: Document },
): { locale: BootstrapLocale; messages: T } {
  const locale = resolveBootstrapLocale(options)
  applyDocumentLocale(locale, options && 'doc' in options ? options.doc : undefined)
  return { locale, messages: catalog[locale] ?? catalog['zh-CN'] }
}

export function formatTemplate(template: string, params: Record<string, string | number>): string {
  return template.replace(/\{(\w+)\}/g, (match, name: string) =>
    params[name] !== undefined ? String(params[name]) : match,
  )
}
