import type { ReactNode } from 'react'

export const avatarShapes = [
  { id: 'round-square', label: '圆角方', body: <rect x="4" y="4" width="24" height="25" rx="8"/> },
  { id: 'circle', label: '小圆团', body: <circle cx="16" cy="17" r="12"/> },
  { id: 'capsule', label: '胶囊', body: <rect x="2" y="7" width="28" height="21" rx="10.5"/> },
  { id: 'bean', label: '小豆子', body: <path d="M10 4C20 1 30 9 29 19c-1 10-12 13-21 9C-1 24 2 16 7 14c5-2-3-8 3-10Z"/> },
  { id: 'egg', label: '小蛋', body: <path d="M16 3C10 3 4 14 4 20c0 7 5 10 12 10s12-3 12-10C28 14 22 3 16 3Z"/> },
  { id: 'soft-triangle', label: '圆三角', body: <path d="M12 5q4-6 8 0l11 19q3 6-4 6H5q-7 0-4-6Z"/> },
  { id: 'hexagon', label: '六边团', body: <path d="M11 3h10q2 0 3 2l7 10q1 2 0 4l-7 10q-1 2-3 2H11q-2 0-3-2L1 19q-1-2 0-4L8 5q1-2 3-2Z"/> },
  { id: 'soft-shield', label: '小护团', body: <path d="M8 4h16q5 0 5 5v8c0 7-6 11-13 14C9 28 3 24 3 17V9q0-5 5-5Z"/> },
  { id: 'arch', label: '小拱门', body: <path d="M4 16a12 12 0 0 1 24 0v11q0 3-3 3H7q-3 0-3-3Z"/> },
  { id: 'pillow', label: '小枕头', body: <path d="M5 4q11 4 22 0 3 0 2 4-3 9 0 18 1 4-2 4-11-4-22 0-3 0-2-4 3-9 0-18-1-4 2-4Z"/> },
  { id: 'soft-diamond', label: '圆菱形', body: <path d="M12 3q4-3 8 0l10 10q3 4 0 8L20 31q-4 3-8 0L2 21q-3-4 0-8Z"/> },
  { id: 'pebble', label: '小石子', body: <path d="M7 6C13 1 26 3 29 12s0 16-10 18S2 26 2 19 3 9 7 6Z"/> },
  { id: 'drop', label: '小水滴', body: <path d="M16 2C12 8 3 12 3 20a13 11 0 0 0 26 0C29 12 20 8 16 2Z"/> },
  { id: 'bell', label: '小布丁', body: <path d="M16 4C8 4 5 10 5 18l-3 8q-1 4 3 3l5-2 6 3 6-3 5 2q4 1 3-3l-3-8C27 10 24 4 16 4Z"/> },
  { id: 'cloud', label: '小云朵', body: <path d="M8 28C0 28-2 16 5 13 3 5 13 1 18 6c8-5 15 3 11 10 7 6 1 13-5 12Z"/> },
  { id: 'ticket', label: '小软片', body: <path d="M7 4h18q4 0 4 4v4q-5 5 0 10v4q0 4-4 4H7q-4 0-4-4v-4q5-5 0-10V8q0-4 4-4Z"/> },
  { id: 'scallop', label: '小花团', body: <path d="M10 5q6-7 12 0 8-1 8 8 6 6 0 12-1 7-10 6-7 5-13-1-8-1-6-10-5-8 2-12 2-4 7-3Z"/> },
  { id: 'oval', label: '小椭圆', body: <ellipse cx="16" cy="17" rx="10" ry="14"/> },
  { id: 'toast', label: '小吐司', body: <path d="M6 13C-2 7 7 2 16 2s18 5 10 11l1 13q0 4-4 4H9q-4 0-4-4Z"/> },
  { id: 'soft-star', label: '小星团', body: <path d="M12 6q4-9 8 0l3 4 4 3q9 4 0 8l-4 3-3 4q-4 9-8 0l-3-4-4-3q-9-4 0-8l4-3Z"/> },
] satisfies { id: string; label: string; body: ReactNode }[]
export const avatarColors = [{"id": "blue", "label": "蓝色", "value": "#4e9cf0"}, {"id": "purple", "label": "紫色", "value": "#956ae9"}, {"id": "coral", "label": "珊瑚", "value": "#ed766e"}, {"id": "orange", "label": "橙色", "value": "#efa052"}, {"id": "amber", "label": "琥珀", "value": "#e8bd50"}, {"id": "green", "label": "绿色", "value": "#6fc99c"}, {"id": "teal", "label": "青色", "value": "#59bfb6"}, {"id": "pink", "label": "粉色", "value": "#df8dbb"}, {"id": "slate", "label": "雾蓝", "value": "#8ba7c4"}, {"id": "cream", "label": "奶油", "value": "#e8ddc9"}]
export type MemberAppearance = { avatar_shape?: string; avatar_color?: string }
export function randomAppearance(): MemberAppearance {
  return { avatar_shape: avatarShapes[Math.floor(Math.random() * avatarShapes.length)].id,
    avatar_color: avatarColors[Math.floor(Math.random() * avatarColors.length)].id }
}
