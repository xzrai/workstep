import { AbsoluteFill, Easing, Img, Sequence, interpolate, useCurrentFrame, useVideoConfig } from 'remotion'
import { fps, timeline, type FrameView, type Region } from './story'
import metadata from './frames.json'

interface FrameData {
  filename: string
  width: number
  height: number
  area: Region | null
}

const frames = metadata as unknown as Record<string, Record<FrameView, FrameData>>
const assets = import.meta.glob('../screenshots/roundtable-walkthrough/*.webp', {
  eager: true, query: '?url', import: 'default',
}) as Record<string, string>
const sourceFor = (frame: FrameData) => assets['../screenshots/roundtable-walkthrough/' + frame.filename]
export const walkthroughPoster = {
  desktop: sourceFor(frames['06-assign']['1440']),
  mobile: sourceFor(frames['06-assign']['390']),
}

const linear = { extrapolateLeft: 'clamp', extrapolateRight: 'clamp' } as const
const easing = { ...linear, easing: Easing.inOut(Easing.cubic) }
const clamp = (value: number, min: number, max: number) => Math.min(max, Math.max(min, value))
const mix = (a: number, b: number, amount: number) => a + (b - a) * amount

function trackCamera(viewport: {width: number; height: number}, shot: FrameData, scale: number, center: readonly [number, number]) {
  const width = shot.width * scale
  const height = shot.height * scale
  const place = (viewportSize: number, imageSize: number, point: number) => imageSize <= viewportSize
    ? (viewportSize - imageSize) / 2
    : clamp(viewportSize / 2 - point * imageSize, viewportSize - imageSize, 0)
  return { left: place(viewport.width, width, center[0]), top: place(viewport.height, height, center[1]), width, height }
}

function FocusedScreenshot({ view, scene }: { view: FrameView; scene: typeof timeline[number] }) {
  const frame = useCurrentFrame()
  const { width, height } = useVideoConfig()
  const phone = view === '390'
  const viewport = { width, height: height - (phone ? 146 : 126) }
  const shot = frames[scene.id][view]
  const rect = scene.region?.[view] ?? shot.area
  if (!rect) throw new Error(`Missing focus rectangle: ${scene.id} (${view})`)

  const center = [rect[0] + rect[2] / 2, rect[1] + rect[3] / 2] as const
  const base = Math.min(width / shot.width, viewport.height / shot.height)
  const fit = Math.min(width / (shot.width * (rect[2] + .075)), viewport.height / (shot.height * (rect[3] + .07)))
  const finalScale = Math.max(base, Math.min(base * (phone ? Math.min(scene.zoom, 1.42) : scene.zoom), fit))
  const zoom = interpolate(frame, [.45 * fps, 1.58 * fps], [0, 1], easing)
  const overview = trackCamera(viewport, shot, base, [.5, .5])
  const focused = trackCamera(viewport, shot, finalScale, center)
  const image = {
    left: mix(overview.left, focused.left, zoom), top: mix(overview.top, focused.top, zoom),
    width: mix(overview.width, focused.width, zoom), height: mix(overview.height, focused.height, zoom),
  }
  const pad = phone ? 4 : 5
  const project = ([left, top, w, h]: Region) => ({
    left: image.left + left * image.width - pad, top: image.top + top * image.height - pad,
    width: w * image.width + 2 * pad, height: h * image.height + 2 * pad,
  })
  const outline = project(rect)
  const target = project(shot.area ?? rect)
  const canClick = scene.click !== false && Boolean(shot.area)
  const brightness = interpolate(frame, [.77 * fps, 1.4 * fps], [0, 1], linear)
  const impact = interpolate(frame, [1.94 * fps, 2.04 * fps, 2.36 * fps], [0, 1, 0], linear)
  const travel = interpolate(frame, [1.12 * fps, 1.88 * fps], [0, 1], easing)
  const visibility = interpolate(frame, [1.04 * fps, 1.25 * fps, 2.66 * fps, 2.95 * fps], [0, 1, 1, 0], linear)

  return <div className="roundtable-animation-shot" style={viewport}>
    <Img src={sourceFor(shot)} alt="" style={image} />
    <div className="roundtable-animation-focus" style={{
      ...outline, opacity: brightness,
      boxShadow: `0 0 0 1800px rgb(9 22 39 / .24), 0 0 0 ${4 + (!scene.region && canClick ? impact * 9 : 0)}px rgb(40 143 255 / .35)`,
    }} />
    {scene.region && canClick && <div className="roundtable-animation-target" style={{
      ...target, opacity: brightness, boxShadow: `0 0 0 ${impact * 8}px rgb(40 143 255 / .35)`,
    }} />}
    {canClick && <div aria-hidden="true" className={`roundtable-animation-pointer${phone ? ' touch' : ''}`} style={{
      left: target.left + target.width / 2 + (1 - travel) * 48,
      top: target.top + target.height / 2 + (1 - travel) * 60,
      opacity: visibility, scale: 1 - impact * .20,
    }} />}
  </div>
}

export function ScreenshotMovie({ view }: { view: FrameView }) {
  return <AbsoluteFill dir="ltr" lang="zh-CN">
    {timeline.map(scene => <Sequence key={scene.id} name={scene.title} from={scene.start} durationInFrames={scene.frames} premountFor={fps}>
      <AbsoluteFill className={`roundtable-animation-frame${view === '390' ? ' phone' : ''}`}>
        <FocusedScreenshot view={view} scene={scene} />
        <div className="roundtable-animation-caption">
          <strong>{scene.title}</strong>
          <span>{scene.note}</span>
        </div>
      </AbsoluteFill>
    </Sequence>)}
  </AbsoluteFill>
}
