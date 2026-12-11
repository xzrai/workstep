import type { CSSProperties, ReactNode } from 'react'
import {
  CalendarDays, Heart, CircleAlert, AudioLines, Keyboard, MicOff, Phone, PhoneOff, Camera, CameraOff, SwitchCamera, ScanFace, ThumbsUp, ThumbsDown, Volume2, VolumeOff, Square, ScanLine, Plug, Archive, BarChart3, Bell, Book, Bookmark, Bot, Check, ChevronDown, ChevronLeft, ChevronRight, CircleDollarSign, Clock, Copy, Download, Drama, Ellipsis, Eraser, Eye, EyeOff,
  ExternalLink, FileText, Folder, FolderOpen, GitFork, GripVertical, Image as ImageIcon, Layers, LayoutGrid, Link, List, Monitor, Smartphone, MousePointer2, PanelTop,
  CircleHelp, Crosshair, Maximize2, Menu, Mic, Lightbulb, LoaderCircle, Minimize2, Minus, Paperclip, Pencil, Play, Plus, RefreshCw, RotateCcw, Settings, Share2, SlidersHorizontal,
  ArrowRight, AtSign, ClipboardList, CodeXml, Compass, ListChecks, House, MessageCircle, MessageCircleHeart, MessagesSquare, PanelsTopLeft, PanelLeftClose, PanelLeftOpen, Radio, Search, Save, ShieldCheck, Sparkles, Table, Terminal, Trash2, Undo2, Upload, User, Users, Webhook, Workflow, X, Zap,
} from 'lucide-react'

import {composerSendGlyphs} from '../skins/composerSendGlyphs'

/** 统一 Icon 库：lucide 图标 + 少量自定义字形（保留既有固定规格） */
const glyphs = {
  calendar: CalendarDays,
  heart: Heart,
  'circle-alert': CircleAlert,
  'thumbs-up': ThumbsUp,
  'thumbs-down': ThumbsDown,
  volume: Volume2,
  'volume-off': VolumeOff,
  square: Square,
  scan: ScanLine,
  plug: Plug,
  menu: Menu,
  'message-circle-heart': MessageCircleHeart,
  'message-circle': MessageCircle,
  'messages-square': MessagesSquare,
  'clipboard-list': ClipboardList,
  'arrow-right': ArrowRight,
  'at-sign': AtSign,
  'panels-top-left': PanelsTopLeft,
  house: House,
  mic: Mic,
  'mic-off': MicOff,
  'audio-lines': AudioLines,
  'code-xml': CodeXml,
  compass: Compass,
  'list-checks': ListChecks,
  phone: Phone,
  'phone-off': PhoneOff,
  keyboard: Keyboard,
  camera: Camera,
  'camera-off': CameraOff,
  'scan-face': ScanFace,
  'switch-camera': SwitchCamera,
  monitor: Monitor,
  'mouse-pointer': MousePointer2,
  'panel-top': PanelTop,
  smartphone: Smartphone,
  archive: Archive,
  'bar-chart': BarChart3,
  bell: Bell,
  book: Book,
  'circle-help': CircleHelp,
  bookmark: Bookmark,
  bot: Bot,
  check: Check,
  'chevron-down': ChevronDown,
  'chevron-left': ChevronLeft,
  'chevron-right': ChevronRight,
  clock: Clock,
  'circle-dollar-sign': CircleDollarSign,
  copy: Copy,
  crosshair: Crosshair,
  download: Download,
  drama: Drama,
  ellipsis: Ellipsis,
  eraser: Eraser,
  eye: Eye,
  'eye-off': EyeOff,
  'external-link': ExternalLink,
  file: FileText,
  folder: Folder,
  'folder-open': FolderOpen,
  'git-fork': GitFork,
  'grip-vertical': GripVertical,
  image: ImageIcon,
  layers: Layers,
  'layout-grid': LayoutGrid,
  lightbulb: Lightbulb,
  link: Link,
  'loader-circle': LoaderCircle,
  list: List,
  'maximize-2': Maximize2,
  'minimize-2': Minimize2,
  minus: Minus,
  'panel-left-close': PanelLeftClose,
  'panel-left-open': PanelLeftOpen,
  paperclip: Paperclip,
  pencil: Pencil,
  play: Play,
  plus: Plus,
  refresh: RefreshCw,
  radio: Radio,
  'rotate-ccw': RotateCcw,
  search: Search,
  save: Save,
  settings: Settings,
  share: Share2,
  shield: ShieldCheck,
  'sliders-horizontal': SlidersHorizontal,
  sparkles: Sparkles,
  table: Table,
  terminal: Terminal,
  trash: Trash2,
  'undo-2': Undo2,
  upload: Upload,
  user: User,
  users: Users,
  webhook: Webhook,
  workflow: Workflow,
  x: X,
  zap: Zap,
} as const

/** 自定义字形（viewBox 0 0 24 24），fill 字形用 `fill` prop 开启 */
const customGlyphs = {
  'quote-circle': {
    viewBox: '0 0 24 24',
    node: <>
      <circle cx="12" cy="12" r="10.5" />
      <path fill="currentColor" stroke="none" d="M9.4 7.7c-1.8 1.1-3 3-3 5 0 1.7.9 2.6 2.1 2.6 1.1 0 1.9-.7 1.9-1.8 0-1.1-.8-1.8-1.9-1.8h-.3c.1-1 .7-2 1.8-2.8l-.6-1.2Zm6.1 0c-1.8 1.1-3 3-3 5 0 1.7.9 2.6 2.1 2.6 1.1 0 1.9-.7 1.9-1.8 0-1.1-.8-1.8-1.9-1.8h-.3c.1-1 .7-2 1.8-2.8l-.6-1.2Z" />
    </>,
  },
  roundtable: {
    viewBox: '0 0 24 24',
    node: <>
      <circle cx="12" cy="13" r="5" />
      <circle cx="12" cy="3.5" r="1.5" />
      <circle cx="4" cy="18" r="1.5" />
      <circle cx="20" cy="18" r="1.5" />
    </>,
  },
  'bot-settings': {
    viewBox: '0 0 28 28',
    node: <>
      <path d="M12 8V4H8M14 20H6a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v3M2 14h2M8 12v4M16 12v2" />
      <Settings x={14} y={14} width={14} height={14} />
    </>,
  },
  send: {viewBox:'0 0 24 24', node: composerSendGlyphs.send.map(path=><path key={path} d={path}/>)},
  'arrow-up': {viewBox:'0 0 24 24', node: composerSendGlyphs['arrow-up'].map(path=><path key={path} d={path}/>)},
  'arrow-right': {viewBox:'0 0 24 24', node: composerSendGlyphs['arrow-right'].map(path=><path key={path} d={path}/>)},
  stop: {
    viewBox: '0 0 24 24',
    node: <rect x="5" y="5" width="14" height="14" rx="2" />,
  },
  'resize-corner': {
    viewBox: '0 0 11 11',
    node: <path d="M10.5 0.5v10h-10" />,
  },
} satisfies Record<string, { viewBox: string; node: ReactNode }>

export type IconName = keyof typeof glyphs | keyof typeof customGlyphs

interface IconProps {
  name: IconName
  size?: number
  strokeWidth?: number
  color?: string
  fill?: boolean
  className?: string
  style?: CSSProperties
}

export default function Icon({
  name,
  size = 16,
  strokeWidth = 2,
  color = 'currentColor',
  fill = false,
  className,
  style,
}: IconProps) {
  if (name in customGlyphs) {
    const { viewBox, node } = customGlyphs[name as keyof typeof customGlyphs]
    return (
      <svg
        width={size}
        height={size}
        viewBox={viewBox}
        fill={fill ? color : 'none'}
        stroke={fill ? 'none' : color}
        strokeWidth={strokeWidth}
        strokeLinecap="round"
        strokeLinejoin="round"
        aria-hidden="true"
        focusable="false"
        data-icon={name}
        className={className}
        style={style}
      >
        {node}
      </svg>
    )
  }
  const Glyph = glyphs[name as keyof typeof glyphs]
  return (
    <Glyph
      width={size}
      height={size}
      strokeWidth={strokeWidth}
      color={color}
      fill={fill ? 'currentColor' : 'none'}
      aria-hidden="true"
      className={className}
      style={style}
    />
  )
}
