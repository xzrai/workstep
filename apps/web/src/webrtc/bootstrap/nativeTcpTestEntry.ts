import './style.css'
import { mountNativeTcpTest } from './nativeTcpTest'
import { selectBootstrapMessages, type BootstrapLocale } from './i18n'
import { consumeWebRtcPairingLink } from '../pairingLink'
import { webrtcDeviceIdFromPath } from '../webrtcLocation'

type NativeTestMessages = { steps: Record<string, string>; connectionTest: Record<string, string> }
declare const __WORKSTEP_RTC_LOCALES__: Record<BootstrapLocale, NativeTestMessages>
const { messages } = selectBootstrapMessages(__WORKSTEP_RTC_LOCALES__)
document.title = messages.connectionTest.title
consumeWebRtcPairingLink()
mountNativeTcpTest(document.getElementById('root')!, webrtcDeviceIdFromPath(), messages)
