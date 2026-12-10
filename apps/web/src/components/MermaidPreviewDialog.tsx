import ImagePreview from './ImagePreview'
import { normalizeMermaidSvg } from '../utils/mermaidSvg'
import { useI18n } from '../i18n'

interface MermaidPreviewDialogProps {
  svg: string
  onClose: () => void
}

export default function MermaidPreviewDialog({ svg, onClose }: MermaidPreviewDialogProps) {
  const { t } = useI18n()
  // Mermaid emits HTML-syntax labels (e.g. unclosed <br> inside foreignObject)
  // that are invalid as XML; a strict parse of those returns Chromium's XML
  // error document, which is what the popup used to show. Normalize first,
  // then round-trip through XML so the data-URL and innerHTML are safe.
  const document = new window.DOMParser().parseFromString(normalizeMermaidSvg(svg), 'image/svg+xml')
  const root = document.documentElement
  if (root.localName !== 'svg') {
    // Unrecoverable: show the original string via the lenient HTML path.
    return <ImagePreview src={`data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`} diagramSvg={svg} alt={t('md.mermaidPreview')} onClose={onClose} />
  }
  root.setAttribute('xmlns', 'http://www.w3.org/2000/svg')
  // Mermaid's percentage width has no intrinsic size when loaded as an image.
  // Give mobile image previews the same dimensions as the SVG's own canvas.
  const viewBox = root.getAttribute('viewBox')?.trim().split(/[ ,]+/).map(Number)
  if (viewBox?.length === 4 && viewBox.every(Number.isFinite) && viewBox[2] > 0 && viewBox[3] > 0) {
    root.setAttribute('width', String(viewBox[2]))
    root.setAttribute('height', String(viewBox[3]))
  }
  const source = new window.XMLSerializer().serializeToString(root)
  return <ImagePreview src={`data:image/svg+xml;charset=utf-8,${encodeURIComponent(source)}`} diagramSvg={source} alt={t('md.mermaidPreview')} onClose={onClose} />
}