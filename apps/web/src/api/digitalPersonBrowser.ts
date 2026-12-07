import {request} from './transport'
export interface DigitalBrowserStatus {
  engine_compatible?:boolean; ready:boolean; driver:boolean; browser:boolean; node:boolean; npm:boolean; builtin:boolean
  version:string; status:string; enabled:boolean; installing:boolean; error:string
}
export type BrowserPanelKey = 'Enter' | 'Tab' | 'Shift+Tab' | 'Backspace' | 'Delete' | 'ArrowLeft' | 'ArrowRight' | 'ArrowUp' | 'ArrowDown'
export type BrowserPanelAction =
  | {operation: 'frame'; viewport_width?: number; viewport_height?: number}
  | {operation: 'take' | 'release' | 'clear' | 'new_tab' | 'close_tab' | 'back' | 'forward'}
  | {operation: 'navigate'; url: string}
  | {operation: 'click'; x: number; y: number; frame_version?: string}
  | {operation: 'scroll'; x: number; y: number; dx: number; dy: number; frame_version?: string}
  | {operation: 'text'; text: string}
  | {operation: 'key'; key: BrowserPanelKey}
export interface BrowserPanelScope {
  project: string
  session: string
  tab_id?: string
}
export interface BrowserPanelFrame {
  url?: string
  tab_id?: string
  tabs?: { id: string; label: string; title?: string }[]
  can_go_back?: boolean
  can_go_forward?: boolean
  image?: string
  available?: boolean
  controlling?: boolean
  resource_limit?: boolean
  tab_reclaimed?: boolean
  tab_limit?: boolean
  adaptive_viewport?: boolean
  frame_pending?: boolean
  frame_version?: string
}
export const digitalBrowserApi={
  panel: (viewer: string, { tab_id, ...scope }: BrowserPanelScope, action: BrowserPanelAction, keepalive = false) =>
    request<BrowserPanelFrame>('/digital-person/browser/panel', {
      method: 'POST', keepalive, body: JSON.stringify({ viewer, ...scope, tab_id: tab_id || undefined, ...action }),
    }),
  status:()=>request<DigitalBrowserStatus>('/digital-person/browser'),
  install:()=>request<DigitalBrowserStatus>('/digital-person/browser/install',{method:'POST'}),
  enable:(enabled:boolean)=>request<DigitalBrowserStatus>('/digital-person/browser',{method:'PUT',body:JSON.stringify({enabled})}),
}
