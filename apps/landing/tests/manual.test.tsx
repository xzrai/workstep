import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import * as manualContent from '../src/manual/content'
import { ManualPage } from '../src/manual/ManualPage'
import { manualChapters, manualGroups, getManualGroups, getManualChapterId, isManualHash } from '../src/manual/content'
import { Nav } from '../src/components/Nav'
import { I18nProvider } from '../src/i18n'

describe('operation manual', () => {
  it('uses the roundtable walkthrough as the only visual in its section', () => {
    for (const embedded of [false, true]) {
      const html = renderToStaticMarkup(<I18nProvider><ManualPage chapterId="chat-skills" embedded={embedded} /></I18nProvider>)
      const section = html.split('<h3>使用圆桌对话</h3>')[1]?.split('</section>')[0] ?? ''
      expect(section).toContain('manual-roundtable-walkthrough')
      expect(section).toContain('播放演示')
      expect(section).toContain('0:42')
      expect(section).toContain('06-assign-1440.webp')
      expect(section).toContain('06-assign-390.webp')
      expect(section.match(/<img\b/g)).toHaveLength(1)
    }
  })
  it('embeds the same chapter without the website home link', () => {
    const html = renderToStaticMarkup(<I18nProvider><ManualPage chapterId="templates-ai-flow" embedded /></I18nProvider>)
    expect(html).toContain('manual-layout--embedded')
    expect(html).toContain('模板与 AI 流程助手')
    expect(html).not.toContain('manual-home')
    expect(html).toContain('manual-search')
  })
  it('documents prototype selection, recovery and the static editing boundary with a real screenshot', () => {
    const section = manualChapters.find(chapter => chapter.id === 'results')!.sections.find(section => section.screenshot?.id === 'prototype-editor')
    expect(section).toBeDefined()
    for (const phrase of ['原型编辑', '右键', '恢复保存', '静态 HTML', '原型助手', '修改历史']) expect(JSON.stringify(section)).toContain(phrase)
    expect(manualContent.screenshotUrl('prototype-editor')).toBeTruthy()
  })
  it('explains connector configuration, real tool testing and session scope without claiming OAuth support', () => {
    const chapter = manualChapters.find(chapter => chapter.id === 'chat-skills')!
    const section = chapter.sections.find(section => section.screenshot?.id === 'connector-settings')
    expect(section).toBeDefined()
    const prose = JSON.stringify(section)
    for (const phrase of ['连接器', '可用项目', '真实调用', '不调用 LLM', '下一条消息', 'Bearer Token', '暂不支持网页 OAuth']) expect(prose).toContain(phrase)
    expect(getManualGroups('连接器').flatMap(group => group.chapters).map(chapter => chapter.id)).toContain('chat-skills')
  })
  it('documents the digital person workspace, memories and explicit media controls', () => {
    const chapter = manualChapters.find(chapter => chapter.id === 'digital-person')!
    expect(chapter).toBeDefined()
    const text = JSON.stringify(chapter)
    for (const phrase of ['数字形象', '常驻记忆', '来源', '立即思考', '渠道机器人', '唤醒', '本人同意']) expect(text).toContain(phrase)
    expect(getManualGroups('数字人').flatMap(group => group.chapters).map(chapter => chapter.id)).toContain('digital-person')
  })
  it('keeps recent settings and editing instructions aligned with current entry points', () => {
    const sections = manualChapters.flatMap(chapter => chapter.sections)
    for (const id of ['conversation-groups', 'artifact-output-template', 'decision-model-settings', 'settings-help', 'prototype-runtime-inspection']) expect(sections.some(section => section.screenshot?.id === id), id).toBe(true)
    const voice = sections.find(section => section.screenshot?.id === 'voice-input')!
    expect(voice.steps.join(' ')).toContain('小喇叭')
    expect(voice.steps.join(' ')).not.toContain('500')
  })
  it('categorizes every chapter exactly once, keeping SDK setup in quick start', () => {
    const ids = manualGroups.flatMap(group => group.chapterIds)
    expect([...ids].sort()).toEqual(manualChapters.map(chapter => chapter.id).sort())
    expect(manualGroups.find(group => group.id === 'getting-started')?.chapterIds).toContain('sdk-installation')
  })
  it('makes custom engine onboarding discoverable and explains import and runtime controls', () => {
    const groups = getManualGroups('自定义引擎')
    expect(groups.flatMap(group => group.chapters).map(chapter => chapter.id)).toContain('custom-engines')
    expect(getManualChapterId('#docs/custom-engines')).toBe('custom-engines')
    const chapter = manualChapters.find(chapter => chapter.id === 'custom-engines')!
    expect(chapter.sections.map(section => section.screenshot?.id)).toEqual(['custom-engine-onboarding', 'custom-engine-import', 'custom-engine-management'])
    const prose = JSON.stringify(chapter)
    for (const phrase of ['自定义接入', '导入引擎', '重新扫描', '停用运行', '下拉显示', '回退版本', '真实验收', '不执行包代码']) expect(prose).toContain(phrase)
  })
  it('documents direct step mentions in task management with their execution boundaries', () => {
    const tasks = manualChapters.find(chapter => chapter.id === 'tasks')!
    const section = tasks.sections.find(section => section.screenshot?.id === 'task-step-mention')
    expect(section).toBeDefined()
    const prose = JSON.stringify(section)
    for (const phrase of ['@', '候选', '接收对象', '插入消息', '重新执行', '从未执行']) expect(prose).toContain(phrase)
    expect(getManualGroups('@').flatMap(group => group.chapters).map(chapter => chapter.id)).toContain('tasks')
  })
  it('searches chapter content across categories without empty groups', () => {
    const groups = getManualGroups('  SDK  ')
    expect(groups.length).toBeGreaterThan(1)
    expect(groups.every(group => group.chapters.length > 0)).toBe(true)
    expect(groups.flatMap(group => group.chapters).some(chapter => chapter.id === 'sdk-installation')).toBe(true)
    expect(getManualGroups('不存在的手册词条12345')).toEqual([])
  })
  it('opens only the current category and highlights deep-linked chapters', () => {
    const html = renderToStaticMarkup(<I18nProvider><ManualPage chapterId="appearance" /></I18nProvider>)
    expect(html).toContain('对话与个性化')
    expect(html.match(/class="manual-group-toggle"[^>]*aria-expanded="true"/g)).toHaveLength(1)
    expect(html).toContain('href="#docs/appearance" aria-current="page"')
    expect(html).not.toContain('href="#docs/sdk-installation"')
  })
  it('shows a clear notice when a declared screenshot is still missing', () => {
    const screenshot = vi.spyOn(manualContent, 'screenshotUrl').mockReturnValue(undefined)
    try {
      const html = renderToStaticMarkup(<I18nProvider><ManualPage chapterId="sdk-installation" /></I18nProvider>)
      expect(html).toContain('本节界面截图待补充')
      expect(html).not.toContain('<img')
    } finally {
      screenshot.mockRestore()
    }
  })
  it('supports shareable chapters without server routing', () => {
    expect(isManualHash('#docs')).toBe(true)
    expect(isManualHash('#docs/sdk')).toBe(true)
    expect(isManualHash('#features')).toBe(false)
    expect(getManualChapterId('#docs/unknown')).toBe(manualChapters[0].id)
  })
  it('exposes the docs link among controls visible on mobile', () => {
    const html = renderToStaticMarkup(<I18nProvider><Nav /></I18nProvider>)
    expect(html).toContain('href="#docs" class="nav-control nav-docs"')
  })
  it('renders the real SDK installation screenshot', () => {
    const html = renderToStaticMarkup(<I18nProvider><ManualPage chapterId="sdk-installation" /></I18nProvider>)
    expect(html).toContain('alt="SDK 引擎安装与版本选择界面"')
    expect(html).toContain('sdk-install-version.jpg')
    expect(html).toContain('loading="lazy"')
  })
  it('keeps chapter and screenshot identifiers unique', () => {
    expect(new Set(manualChapters.map(c => c.id)).size).toBe(manualChapters.length)
    const ids = manualChapters.flatMap(c => c.sections.flatMap(s => s.screenshot ? [s.screenshot.id] : []))
    expect(new Set(ids).size).toBe(ids.length)
    expect(manualChapters.every(c => c.sections.length > 0 && c.sections.every(s => s.steps.length > 0))).toBe(true)
  })
  it('renders navigation, actionable steps and SDK-first guidance', () => {
    const html = renderToStaticMarkup(<I18nProvider><ManualPage chapterId={manualChapters[0].id} /></I18nProvider>)
    expect(html).toContain('操作手册')
    expect(html).toContain('SDK')
    expect(html).toContain('href="#docs/')
    expect(html).toContain('<ol')
    expect(html).not.toContain('src="undefined"')
  })
})
