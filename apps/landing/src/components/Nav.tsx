import { Moon, Sun } from 'lucide-react'
import { useState } from 'react'
import { useI18n, supportedLanguages, type Lang } from '../i18n'
import { applyTheme, initialTheme, nextTheme } from '../theme'
import { RELEASES_URL, REPOSITORY_URL } from '../config/downloads'

export function Nav() {
  const { t, lang, setLang } = useI18n()
  const [theme, setTheme] = useState(initialTheme)
  const themeLabel = theme === 'light' ? t('nav.themeDark') : t('nav.themeLight')

  const handleThemeToggle = () => {
    const next = nextTheme(theme)
    applyTheme(next)
    setTheme(next)
  }

  return (
    <header className="nav">
      <div className="container nav-row">
        <a className="brand" href="#top">
          <span className="brand-mark" aria-hidden="true" />
          WorkStep
        </a>
        <nav className="nav-links" aria-label="main">
          <a className="nav-control" href="#features">{t('nav.features')}</a>
          <a className="nav-control" href="#remote">{t('nav.remote')}</a>
          <a className="nav-control" href="#demos">{t('nav.demos')}</a>
          <a className="nav-control" href="#workflow">{t('nav.workflow')}</a>
        </nav>
        <div className="nav-spacer" />
        <div className="nav-actions">
          <a href="#docs" className="nav-control nav-docs">{t('common.docs')}</a>
          <a href={REPOSITORY_URL} className="nav-control nav-github" target="_blank" rel="noreferrer">GitHub ↗</a>
          <select className="nav-control nav-lang" aria-label={t('nav.language')} value={lang} onChange={event => setLang(event.target.value as Lang)}>
            {supportedLanguages.map(({ locale, label }) => <option key={locale} value={locale}>{label}</option>)}
          </select>
          <button
            type="button"
            className="nav-control nav-theme"
            aria-label={themeLabel}
            aria-pressed={theme === 'dark'}
            title={themeLabel}
            onClick={handleThemeToggle}
          >
            {theme === 'light' ? <Moon size={16} aria-hidden="true" /> : <Sun size={16} aria-hidden="true" />}
          </button>
          <a href={RELEASES_URL} className="nav-control nav-download">
            {t('common.download')}
          </a>
        </div>
      </div>
    </header>
  )
}
