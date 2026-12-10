import './helpers/domEnv.ts'

import assert from 'node:assert/strict'
import test from 'node:test'

import { normalizeMermaidSvg, strictXmlParseFailed } from '../src/utils/mermaidSvg.ts'

/* Mermaid serializes HTML labels (architecture-beta edge labels are the
   reported case) with an unclosed <br> inside <p>, which is invalid XML and
   made the enlarged preview render Chromium's XML error page. */

const htmlLabelSvg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50">'
  + '<foreignObject width="80" height="30"><p xmlns="http://www.w3.org/1999/xhtml">握手<br>鉴权</p></foreignObject></svg>'

test('normalizes Mermaid HTML-syntax labels into strict-XML SVG', () => {
  const normalized = normalizeMermaidSvg(htmlLabelSvg)
  assert.match(normalized, /<br\s*\/>/)
  const strict = new window.DOMParser().parseFromString(normalized, 'image/svg+xml')
  assert.equal(strictXmlParseFailed(strict), false)
  assert.equal(strict.documentElement.localName, 'svg')
  assert.match(strict.documentElement.textContent ?? '', /握手/)
  assert.match(strict.documentElement.textContent ?? '', /鉴权/)
})

test('passes well-formed SVG through untouched', () => {
  const svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10"/></svg>'
  assert.equal(normalizeMermaidSvg(svg), svg)
})

test('keeps the original string when the HTML re-parse cannot recover an SVG root', () => {
  // Fails strict XML (unclosed <br>) but contains no SVG element to recover.
  const fragment = '<div><br></div>'
  assert.equal(normalizeMermaidSvg(fragment), fragment)
})