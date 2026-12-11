import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'

const source = await readFile(
  new URL('../src/pages/TemplateSettings.tsx', import.meta.url),
  'utf8',
)
const panelSource = await readFile(
  new URL('../src/components/AiFlowEditorPanel.tsx', import.meta.url),
  'utf8',
).catch(() => '')
const canvasEditorSource = await readFile(
  new URL('../src/pages/CanvasEditor.tsx', import.meta.url),
  'utf8',
)

test('template editor sits above settings and below confirmation dialogs', async () => {
  const settingsCss = await readFile(new URL('../src/pages/SettingsPage.css', import.meta.url), 'utf8')
  const editorCss = await readFile(new URL('../src/pages/TemplateSettings.css', import.meta.url), 'utf8').catch(() => '')
  const confirmSource = await readFile(new URL('../src/components/ConfirmDialog.tsx', import.meta.url), 'utf8')
  const canvasCss = await readFile(new URL('../src/components/FlowCanvas.css', import.meta.url), 'utf8')
  const settingsLayer = Number(settingsCss.match(/\.modal-overlay\.settings-dialog-overlay\s*\{[^}]*z-index:\s*(\d+)/)?.[1])
  const editorLayer = Number(editorCss.match(/\.template-editor-overlay\s*\{[^}]*z-index:\s*(\d+)/)?.[1])
  const confirmLayer = Number(confirmSource.match(/zIndex\s*=\s*(\d+)/)?.[1])
  const menuLayer = Number(canvasCss.match(/\.flow-canvas-dropdown\s*\{[^}]*z-index:\s*(\d+)/)?.[1])
  assert.match(source, /import '\.\/TemplateSettings\.css'/)
  assert.match(source, /editing && createPortal\(\s*<div className="template-editor-overlay">/)
  assert.ok(editorLayer > settingsLayer, 'template editor must cover settings')
  assert.ok(confirmLayer > editorLayer, 'confirmation dialogs must cover the editor')
  assert.ok(menuLayer > editorLayer && menuLayer < confirmLayer, 'portaled canvas menus must cover the editor and stay below confirmations')
})

test('template editor reuses the shared AI flow editor with isolated template context', () => {
  assert.match(source, /import AiFlowEditorPanel from '..\/components\/AiFlowEditorPanel'/)
  assert.match(panelSource, /import AiFlowChat from '.\/AiFlowChat'/)
  assert.match(source, /useProjectStore\(\(state\) => state\.activeProject\)/)
  assert.match(source, /ref=\{canvasRef\}/)
  assert.match(source, /<AiFlowEditorPanel/)
  assert.match(source, /projectId=\{activeProject\?\.id \|\| ''\}/)
  assert.match(source, /workflowId=\{`template:\$\{editing\.id\}`\}/)
  assert.match(source, /getCanvasSteps=\{\(\) => canvasRef\.current\?\.getSteps\(\)\}/)
  assert.match(source, /canvasRef\.current\?\.loadSteps\(steps\)/)
})

test('template AI editor guards manual changes and running generation on close', () => {
  assert.match(source, /useFlowProposalConfirmation\(`template:\$\{editing\?\.id\}`\)/)
  assert.match(source, /if \(canvasDirty\) return proposalConfirmation\.request\(steps,/)
  assert.match(source, /open=\{proposalConfirmation\.steps !== null\}/)
  assert.match(source, /onConfirm=\{\(\) => void proposalConfirmation\.confirm\(\)\}/)
  assert.match(source, /onCancel=\{proposalConfirmation\.cancel\}/)
  assert.match(source, /if \(aiGenBusy\) \{ setAiConfirmClose\(true\); return \}/)
  assert.match(source, /open=\{aiConfirmClose\}/)
})

test('flow assistant toolbar button toggles its open panel', () => {
  for (const editorSource of [canvasEditorSource, source]) {
    assert.match(editorSource, /aria-expanded=\{aiPanelOpen\}/)
    assert.match(editorSource, /if \(aiPanelOpen\) \{\s*requestCloseAiPanel\(\)\s*return\s*\}/)
    assert.match(editorSource, /onClick=\{toggleAiPanel\}/)
  }
})
