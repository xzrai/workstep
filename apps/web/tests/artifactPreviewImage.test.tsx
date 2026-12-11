import './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { fsApi } from '../src/api/client'
import ArtifactPreview from '../src/components/ArtifactPreview'
import { I18nProvider } from '../src/i18n'
import { installDomEnvironment } from './helpers/domEnv'

test('artifact images zoom in and reset on mouse double-click or touch double-tap', async t => {
  const { window, document } = installDomEnvironment()
  t.mock.method(fsApi, 'preview', async () => ({
    type: 'image',
    content: '/preview.png',
    content_type: 'image/png',
    file_size: 64,
    extension: '.png',
  }))
  const root = createRoot(document.body.appendChild(document.createElement('div')))

  try {
    await act(async () => root.render(<I18nProvider><ArtifactPreview path="/preview.png" /></I18nProvider>))
    const image = document.querySelector<HTMLImageElement>('.artifact-image-preview img')
    assert.ok(image)
    const viewport = image.parentElement!
    viewport.getBoundingClientRect = () => ({ left: 0, top: 0, width: 300, height: 200 }) as DOMRect

    const doubleClick = () => act(async () => {
      image.dispatchEvent(new window.MouseEvent('dblclick', { bubbles: true, clientX: 200, clientY: 100 }))
    })
    await doubleClick()
    assert.equal(image.style.transform, 'translate(-50px, 0px) scale(2)')
    await doubleClick()
    assert.equal(image.style.transform, 'translate(0px, 0px) scale(1)')

    const doubleTap = () => act(async () => {
      for (let tap = 0; tap < 2; tap++) {
        for (const type of ['pointerdown', 'pointerup']) {
          image.dispatchEvent(new window.PointerEvent(type, {
            bubbles: true, pointerType: 'touch', pointerId: 1, clientX: 200, clientY: 100,
          }))
        }
      }
    })
    await doubleTap()
    assert.equal(image.style.transform, 'translate(-50px, 0px) scale(2)')
    await doubleTap()
    assert.equal(image.style.transform, 'translate(0px, 0px) scale(1)')
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})
