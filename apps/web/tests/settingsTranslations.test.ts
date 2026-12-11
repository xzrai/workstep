import assert from 'node:assert/strict'
import test from 'node:test'
import { flatten } from '../src/i18n'
import { zhCN } from '../src/i18n/locales/zh-CN'
import { enUS } from '../src/i18n/locales/en-US'
import { zhTW } from '../src/i18n/locales/zh-TW'
import { jaJP } from '../src/i18n/locales/ja-JP'
import { frFR } from '../src/i18n/locales/fr-FR'
import { deDE } from '../src/i18n/locales/de-DE'
import { ar } from '../src/i18n/locales/ar'

// Settings also use shared controls, engine forms, onboarding and device capabilities.
export const settingsNamespaces = new Set([
  'engineLogin',
  'voiceprint',
  'faceEnrollment',
  'faceWelcome',
  'faceRecognition',
  'speechModes',
  'asr',
  'tts',
  'voiceWake',
  'digitalPerson',
  'digitalMemoryView',
  'decisionModels',
  'decisionEvaluation',
  'connectors',
  'channelDirectory',
  'voiceModel',
  'speech',
  'builtinContent',
  'skinExtensions',
  'roleCenter',
  'languages',
  'skins',
  'notificationTemplate',
  'notificationHooks',
  'workflowHooks',
  'gatewayLogout',
  'sandbox',
  'channelBot',
  'gitSettings',
  'common',
  'engine',
  'engineForm',
  'templateSettings',
  'skillCenter',
  'settings',
  'providerSettings',
  'remoteAccess',
  'projectSettings',
  'webrtcP2p',
  'onboarding',
  'gatewayPlatform',
  'nav',
  'coord',
  'statistics',
  'projectStorage',
  'manualHelp',
  'gatewayLocalFallbackError',
  'enginePermission',
])
const source = flatten(zhCN)
const keys = Object.keys(source).filter(key => settingsNamespaces.has(key.split('.')[0])
  || key === 'chatSession.systemPromptPlaceholder')
const dictionaries = { 'en-US': enUS, 'zh-TW': zhTW, 'ja-JP': jaJP, 'fr-FR': frFR, 'de-DE': deDE, ar }

for (const [locale, dictionary] of Object.entries(dictionaries)) {
  test(`${locale} settings translations are complete and preserve interpolation`, () => {
    const messages = flatten(dictionary)
    const missing = keys.filter(key => !messages[key]?.trim())
    assert.deepEqual(missing, [], 'Missing settings translations')
    const untranslated = keys.filter(key => {
      const value = messages[key]
      if (['en-US', 'fr-FR', 'de-DE', 'ar'].includes(locale)) return /\p{Script=Han}/u.test(value)
      // Short shared Han labels (e.g. 保存) are legitimate Japanese and Traditional Chinese.
      return value === source[key] && value.length > 8 && /[设置语载项显发关开体网输读选认记个]/u.test(value)
    })
    assert.equal(untranslated.length, 0, `Untranslated settings entries (${untranslated.length}): ${untranslated.slice(0, 20).join(', ')}`)
    for (const key of keys) {
      assert.deepEqual(messages[key].match(/\{\w+\}/g)?.sort(), source[key].match(/\{\w+\}/g)?.sort(), `${locale}: ${key}`)
    }
  })
}

// These literals must remain executable or recognizable across language switches.
test('settings translations preserve API paths, command arguments and protocol identifiers', () => {
  const contracts = {
    'decisionModels.urlHint': ['/v1/systemone', '/v1'],
    'providerSettings.protocolsHint': ['/models', '/v1/models'],
    'sandbox.compatibilityDescription': ['SYS_ADMIN', 'seccomp'],
    'channelBot.slackHint': ['connections:write', 'chat:write', 'app_mentions:read', 'im:history', 'app_mention', 'message.im'],
    'channelBot.feishuHint': ['im.message.receive_v1', 'card.action.trigger'],
    'connectors.argsInvalid': ['-y', 'example-server'],
  }
  for (const [locale, dictionary] of Object.entries(dictionaries)) {
    const messages = flatten(dictionary)
    for (const [key, literals] of Object.entries(contracts)) {
      for (const literal of literals) assert.ok(messages[key].includes(literal), `${locale}: ${key}: ${literal}`)
    }
  }
})
