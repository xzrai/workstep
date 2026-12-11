export type FrameView = '1440' | '390'
export type Region = readonly [number, number, number, number]

export interface Scene {
  id: string
  title: string
  note: string
  seconds: number
  chapter: string
  zoom: number
  region?: Record<FrameView, Region>
  click?: boolean
}

export const fps = 30

// Rectangles use screenshot-relative coordinates; buttons reuse captured bounds.
const scenes: Scene[] = [
  { id: '01-plus', title: '新建对话', note: '点「新建对话」或「＋」', seconds: 3.4, chapter: 'new', zoom: 2.2 },
  { id: '02-kind', title: '选「圆桌会话」', note: '创建后，第一位成员是协调', seconds: 3.8, chapter: 'new', zoom: 2.2 },
  { id: '04-send', title: '把目标发给协调', note: '示例：给手机端加一个断网提示', seconds: 4.6, chapter: 'assign', zoom: 1.75,
    region: {'1440':[.53,.88,.46,.115],'390':[.025,.84,.95,.147]} },
  { id: '06-assign', title: '看清谁先做', note: '开发先实现，测试等开发交付', seconds: 4.8, chapter: 'assign', zoom: 1.7,
    region: {'1440':[.50,.15,.37,.51],'390':[.04,.34,.82,.36]}, click: false },
  { id: '07-insert', title: '点名开发，补充一句', note: '「恢复网络后自动收起提示。」', seconds: 4.7, chapter: 'steer', zoom: 1.75,
    region: {'1440':[.53,.83,.46,.165],'390':[.026,.80,.95,.189]} },
  { id: '09a-board-overview', title: '交付后，打开看板', note: '这里能看到总目标、完成总结和成员成果', seconds: 4.8, chapter: 'board', zoom: 1.55,
    region: {'1440':[.49,.105,.47,.44],'390':[.023,.133,.95,.292]}, click: false },
  { id: '09-board', title: '在看板底部创建任务', note: '把圆桌成果交给后续工作流', seconds: 3.8, chapter: 'board', zoom: 2.0 },
  { id: '10-task', title: '选好工作流，再创建', note: '这里选择「发布验收」', seconds: 4.1, chapter: 'task', zoom: 1.7,
    region: {'1440':[.276,.384,.452,.245],'390':[.032,.36,.936,.28]} },
  { id: '10b-task-created', title: '看到对勾，点「查看任务」', note: '圆桌的成果已经写入任务', seconds: 4.2, chapter: 'task', zoom: 1.9,
    region: {'1440':[.292,.382,.416,.245],'390':[.036,.375,.929,.252]} },
  { id: '10c-task-opened', title: '打开任务详情', note: '核对内容后，按需要启动工作流', seconds: 3.8, chapter: 'task', zoom: 1.62,
    region: {'1440':[.22,.014,.56,.174],'390':[.016,.009,.965,.127]}, click: false },
]

export const chapters = [
  ['new', '新建'], ['assign', '发送与分工'], ['steer', '运行中补充'], ['board', '看板'], ['task', '创建任务'],
]

let total = 0
export const timeline = scenes.map(scene => {
  const frames = Math.round(scene.seconds * fps)
  const slot = { ...scene, start: total, frames }
  total += frames
  return slot
})
export const duration = total
