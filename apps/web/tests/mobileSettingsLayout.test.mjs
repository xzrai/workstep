import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'

const mobileCss = await readFile(new URL('../src/mobile.css', import.meta.url), 'utf8')
const settingsSource = await readFile(new URL('../src/pages/SettingsPage.tsx', import.meta.url), 'utf8')
const engineSettingsSource = await readFile(new URL('../src/components/EngineSettingsPanel.tsx', import.meta.url), 'utf8')
const providerSource = await readFile(new URL('../src/pages/ProviderSettings.tsx', import.meta.url), 'utf8')
const pricingSource = await readFile(new URL('../src/pages/ModelPricingSettings.tsx', import.meta.url), 'utf8')

test('mobile switches and checkbox rows align to the shared button height', () => {
  assert.match(settingsSource, /className="settings-switch"/)
  assert.match(settingsSource, /className="settings-switch-thumb"/)
  assert.match(pricingSource, /className="settings-switch"/)
  assert.match(pricingSource, /className="settings-switch-thumb"/)
  assert.match(mobileCss, /\.settings-switch\s*\{[^}]*width:\s*52px[^}]*height:\s*var\(--mobile-button-height\)/s)
  assert.match(mobileCss, /\.settings-switch-thumb\s*\{[^}]*width:\s*28px[^}]*height:\s*28px/s)
  assert.match(mobileCss, /input\[type="checkbox"\]:not\(\[role="switch"\]\)\s*\{[^}]*width:\s*16px[^}]*height:\s*16px/s)
  assert.match(mobileCss, /input\[type="checkbox"\]\[role="switch"\]\s*\{[^}]*appearance:\s*none[^}]*width:\s*52px[^}]*height:\s*var\(--mobile-button-height\)/s)
  assert.match(mobileCss, /label:has\(> input\[type="checkbox"\]\)\s*\{[^}]*min-height:\s*var\(--mobile-button-height\)/s)
  assert.match(providerSource, /className="settings-switch"\s+role="switch"/)
})

test('provider settings stack heading, actions and card controls on mobile', () => {
  assert.match(providerSource, /className="provider-settings-page"/)
  assert.match(providerSource, /className="provider-settings-header"/)
  assert.match(providerSource, /className="provider-settings-header-actions"/)
  assert.match(providerSource, /className=\{`provider-settings-card-row/)
  assert.match(providerSource, /className="provider-settings-card-actions"/)
  assert.match(mobileCss, /\.provider-settings-header\s*\{[^}]*flex-direction:\s*column/s)
  assert.match(mobileCss, /\.provider-settings-card-row\s*\{[^}]*grid-template-columns:\s*34px minmax\(0, 1fr\)/s)
  assert.match(mobileCss, /\.provider-settings-card-actions\s*\{[^}]*grid-column:\s*1 \/ -1/s)
})

test('engine settings keep descriptions readable and actions on a single footer row', () => {
  assert.match(settingsSource, /<EngineSettingsPanel/)
  assert.match(engineSettingsSource, /className="engine-settings-page"/)
  assert.match(engineSettingsSource, /className="engine-settings-header"/)
  assert.match(engineSettingsSource, /className="engine-settings-section-heading"/)
  assert.match(engineSettingsSource, /className="engine-settings-card-summary"/)
  assert.match(engineSettingsSource, /className="engine-settings-card-foot"/)
  assert.match(engineSettingsSource, /className="engine-settings-card-actions"/)
  assert.match(mobileCss, /\.engine-settings-header\s*\{[^}]*flex-direction:\s*column/s)
  assert.match(mobileCss, /\.engine-settings-card-actions\s*\{[^}]*flex-wrap:\s*nowrap/s)
})

test('settings save actions stay at the end of their line when notices wrap', async () => {
  for (const component of ['AssistantEngineSettings', 'BotSettingsEditor']) {
    const source = await readFile(new URL(`../src/components/${component}.tsx`, import.meta.url), 'utf8')
    assert.match(source, /className="settings-action-group settings-save-actions"/)
  }
  assert.match(mobileCss, /\.settings-save-actions\s*\{[^}]*margin-inline-start:\s*auto/)
})
