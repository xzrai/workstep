/* Mermaid serializes HTML labels (e.g. <p>…<br>…</p> inside foreignObject)
   with HTML syntax, which is valid in a document but not as XML. Consumers
   that parse the SVG strictly — the enlarged preview (DOMParser
   'image/svg+xml') and PNG export (Image decode) — would otherwise render
   Chromium's XML error page or fail to decode. Re-serialize through the HTML
   parser only when the strict parse fails, so well-formed SVG is passed
   through untouched. */

export function strictXmlParseFailed(document: Document): boolean {
  // Both Chrome and the test DOM expose a <parsererror> element when the
  // strict XML parse fails; Chrome also swaps in an <html> error wrapper.
  return document.getElementsByTagName('parsererror').length > 0
}

/**
 * Return an SVG that survives strict XML parsing. Falls back to the original
 * string when the HTML re-parse cannot recover a usable root element.
 */
export function normalizeMermaidSvg(svg: string): string {
  const strict = new window.DOMParser().parseFromString(svg, 'image/svg+xml')
  if (!strictXmlParseFailed(strict)) return svg
  const html = new window.DOMParser().parseFromString(svg, 'text/html')
  const root = html.documentElement.tagName === 'svg'
    ? html.documentElement
    : html.documentElement.querySelector('svg')
  if (!root) return svg
  if (!root.getAttribute('xmlns')) root.setAttribute('xmlns', 'http://www.w3.org/2000/svg')
  return new window.XMLSerializer().serializeToString(root)
}