import { useEffect, useMemo, useRef, useState } from 'react'
import { Player, type PlayerRef } from '@remotion/player'
import { Play } from 'lucide-react'
import { useI18n } from '../../i18n'
import { ScreenshotMovie, walkthroughPoster } from './ScreenshotMovie'
import { chapters, duration, fps, timeline, type FrameView } from './story'
import './roundtable-walkthrough.css'

const playerStyle = { width: '100%' }
const timeText = (frame: number) => {
  const seconds = Math.floor(frame / fps)
  return Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0')
}

function WalkthroughPlayback() {
  const { t } = useI18n()
  const player = useRef<PlayerRef>(null)
  const playbackButton = useRef<HTMLButtonElement>(null)
  const slider = useRef<HTMLInputElement>(null)
  const [view, setView] = useState<FrameView>(() => matchMedia('(max-width: 660px)').matches ? '390' : '1440')
  const [chapter, setChapter] = useState(timeline[0].chapter)
  const [playing, setPlaying] = useState(true)
  const [ended, setEnded] = useState(false)
  const [elapsed, setElapsed] = useState('0:00')
  const inputProps = useMemo(() => ({ view }), [view])

  useEffect(() => {
    const instance = player.current
    if (!instance) return
    playbackButton.current?.focus({ preventScroll: true })
    const tick = ({ detail }: { detail: { frame: number } }) => {
      const frame = detail.frame
      const scene = timeline.find(shot => frame < shot.start + shot.frames) ?? timeline.at(-1)!
      setChapter(scene.chapter)
      if (slider.current) slider.current.value = String(frame)
      setElapsed(timeText(frame))
      setEnded(frame >= duration - 1)
    }
    const play = () => { setPlaying(true); setEnded(false) }
    const pause = () => setPlaying(false)
    instance.addEventListener('frameupdate', tick)
    instance.addEventListener('play', play)
    instance.addEventListener('pause', pause)
    instance.addEventListener('ended', pause)
    return () => {
      instance.removeEventListener('frameupdate', tick)
      instance.removeEventListener('play', play)
      instance.removeEventListener('pause', pause)
      instance.removeEventListener('ended', pause)
    }
  }, [])

  return <>
    <div className="roundtable-walkthrough-views" lang="zh-CN" aria-label="界面尺寸">
      <button type="button" aria-pressed={view === '1440'} onClick={() => setView('1440')}>桌面</button>
      <button type="button" aria-pressed={view === '390'} onClick={() => setView('390')}>手机</button>
    </div>
    <div className={`roundtable-walkthrough-player${view === '390' ? ' phone' : ''}`}>
      <Player ref={player} component={ScreenshotMovie} inputProps={inputProps} durationInFrames={duration}
        compositionWidth={view === '390' ? 500 : 1120} compositionHeight={view === '390' ? 900 : 744}
        fps={fps} style={playerStyle} autoPlay initiallyMuted clickToPlay numberOfSharedAudioTags={0}
        moveToBeginningWhenEnded={false}
        errorFallback={() => <p role="alert">{t('walkthrough.loadError')}</p>} />
      <div className="roundtable-walkthrough-controls">
        <button type="button" ref={playbackButton} onClick={event => {
          const instance = player.current
          if (!instance) return
          if (instance.isPlaying()) instance.pause()
          else {
            if (instance.getCurrentFrame() >= duration - 1) instance.seekTo(0)
            instance.play(event)
          }
        }}>{t(playing ? 'common.pause' : ended ? 'common.restart' : 'common.play')}</button>
        <input ref={slider} type="range" min={0} max={duration - 1} defaultValue={0} aria-label={t('walkthrough.progress')}
          onChange={event => player.current?.seekTo(Number(event.target.value))} />
        <span dir="ltr">{elapsed} / {timeText(duration)}</span>
        <button type="button" aria-label={t('manual.enlarge')} onClick={() => player.current?.requestFullscreen()}>{t('manual.enlarge')}</button>
      </div>
    </div>
    <div className="roundtable-walkthrough-chapters" role="group" aria-label={t('walkthrough.chaptersLabel')} lang="zh-CN">
      {chapters.map(([key, title]) => <button type="button" key={key} aria-current={key === chapter ? 'step' : undefined} onClick={event => {
        const next = timeline.find(shot => shot.chapter === key)
        if (!next) return
        player.current?.seekTo(next.start)
        player.current?.play(event)
        setChapter(key)
      }}>{title}</button>)}
    </div>
  </>
}

export function RoundtableWalkthrough() {
  const { t } = useI18n()
  const [started, setStarted] = useState(false)

  return <figure className="manual-roundtable-walkthrough">
    {started ? <WalkthroughPlayback /> : <button className="roundtable-walkthrough-start" type="button" onClick={() => setStarted(true)}>
      <picture>
        <source media="(max-width: 660px)" srcSet={walkthroughPoster.mobile} />
        <img src={walkthroughPoster.desktop} alt="" loading="lazy" />
      </picture>
      <span className="btn btn-primary roundtable-walkthrough-play">
        <Play size={17} fill="currentColor" aria-hidden="true" />
        {t('walkthrough.play')} <span dir="ltr">{timeText(duration)}</span>
      </span>
    </button>}
  </figure>
}
