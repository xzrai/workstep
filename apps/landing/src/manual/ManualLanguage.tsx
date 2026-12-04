import { useEffect, useRef, useState, type ReactNode } from 'react'
import { RotateCw } from 'lucide-react'
import { useI18n } from '../i18n'
import { hasManualChapters, loadManualChapters } from './content'

export function ManualLanguage({ children, guide = false }: { children: ReactNode; guide?: boolean }) {
  const { lang, t } = useI18n()
  const placeholder = useRef<HTMLElement>(null)
  const [attempt, setAttempt] = useState(0)
  const [failed, setFailed] = useState(false)
  const [, refresh] = useState(0)
  const ready = hasManualChapters(lang)

  useEffect(() => {
    if (ready) return
    let active = true
    const load = () => {
      loadManualChapters(lang).then(
        () => { if (active) refresh(n => n + 1) },
        () => { if (active) setFailed(true) },
      )
    }
    let observer: IntersectionObserver | undefined
    if (guide && placeholder.current && 'IntersectionObserver' in window) {
      observer = new IntersectionObserver(entries => {
        if (entries.some(entry => entry.isIntersecting)) { observer?.disconnect(); load() }
      }, { rootMargin: '400px' })
      observer.observe(placeholder.current)
    } else load()
    return () => { active = false; observer?.disconnect() }
  }, [attempt, guide, lang, ready])

  if (ready) return children
  return <section id={guide ? 'start' : 'manual'} ref={placeholder} className="section container" aria-busy={!failed}>
    {failed && <button type="button" className="btn btn-ghost" onClick={() => {
      setFailed(false)
      setAttempt(n => n + 1)
    }}><RotateCw size={16} />{t('manual.title')}</button>}
  </section>
}
