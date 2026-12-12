import assert from 'node:assert/strict'
import test from 'node:test'
import { readFile } from 'node:fs/promises'

const appSource = await readFile(new URL('../src/App.tsx', import.meta.url), 'utf8')
const settingsSource = await readFile(new URL('../src/pages/SettingsPage.tsx', import.meta.url), 'utf8')
const engineSettingsSource = await readFile(new URL('../src/components/EngineSettingsPanel.tsx', import.meta.url), 'utf8')
const promptEnhanceSource = await readFile(new URL('../src/pages/PromptEnhanceSettings.tsx', import.meta.url), 'utf8')
const firstUseSource = await readFile(new URL('../src/components/FirstUseDialog.tsx', import.meta.url), 'utf8')

test('the app presents first-use user-name setup', () => {
  assert.match(appSource, /<FirstUseDialog \/>/)
})

// 组装检查：首次进入必须把引导清单接起来，行为由 firstUseDialog.test.tsx 覆盖
test('first-use setup wires the guided checklist instead of only dismissing it', () => {
  assert.match(firstUseSource, /useOnboardingStore\.getState\(\)\.start\(\)/)
  assert.match(firstUseSource, /dismissOnboarding/)
  assert.match(firstUseSource, /onboarding\.quickStart/)
  assert.match(firstUseSource, /onboarding\.skipGuide/)
})

test('system settings keeps identity while appearance owns language and fonts', () => {
  assert.match(settingsSource, /activeSection === 'system'/)
  assert.match(settingsSource, /settings\.userName/)
  assert.doesNotMatch(settingsSource, /settings\.fontSize/)
  assert.match(settingsSource, /<AppearanceSettings/)
  assert.doesNotMatch(settingsSource, /setLocale|settings-system-language-options/)
  assert.doesNotMatch(settingsSource, /activeSection === 'language'/)
})

test('execution engine settings show the saved model and only refresh from the refresh button', () => {
  assert.match(settingsSource, /<EngineSettingsPanel/)
  const modelSelect = engineSettingsSource.match(/<Select\s+id=\{`default-model-\$\{engine\.id\}`\}[\s\S]*?<\/Select>/)?.[0] || ''
  assert.match(engineSettingsSource, /engine\.default_model/)
  assert.doesNotMatch(modelSelect, /loadEngineModels/)
  assert.match(engineSettingsSource, /onClick=\{\(\) => void loadEngineModels\(engine\.id, true\)\}/)
  assert.match(engineSettingsSource, /const openConfigDialog = \(engineId: string\) => \{\s*if \(!modelsLoading\[engineId\]\) void loadEngineModels\(engineId, false\)/)
  assert.match(promptEnhanceSource, /providerApi\.models\(providerId, true, protocol\)/)
})
