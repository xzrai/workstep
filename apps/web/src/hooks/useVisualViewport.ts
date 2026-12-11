import { useEffect } from 'react'

/** Browser chrome and the on-screen keyboard may shrink the visual viewport. */
export function useVisualViewport(enabled = true) {
  useEffect(() => {
    // The Android Activity resizes its WebView for the IME. Let CSS follow that
    // viewport even when the last visualViewport event still has the keyboard height.
    if (!enabled || window.WorkStepAndroid) return
    const viewport = window.visualViewport
    const update = () => {
      // Pinch zoom should not resize the application beneath the user's fingers.
      if (viewport && viewport.scale !== 1) return
      document.documentElement.style.setProperty('--app-viewport-height', `${viewport?.height ?? window.innerHeight}px`)
    }
    update()
    viewport?.addEventListener('resize', update)
    window.addEventListener('resize', update)
    return () => {
      viewport?.removeEventListener('resize', update)
      window.removeEventListener('resize', update)
      document.documentElement.style.removeProperty('--app-viewport-height')
    }
  }, [enabled])
}
