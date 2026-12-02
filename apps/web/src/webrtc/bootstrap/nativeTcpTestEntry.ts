import './style.css'
import { mountNativeTcpTest } from './nativeTcpTest'
import { consumeWebRtcPairingLink } from '../pairingLink'
import { webrtcDeviceIdFromPath } from '../webrtcLocation'

declare const __WORKSTEP_RTC_MESSAGES__: { steps: Record<string, string>; connectionTest: Record<string, string> }
consumeWebRtcPairingLink()
mountNativeTcpTest(document.getElementById('root')!, webrtcDeviceIdFromPath(), __WORKSTEP_RTC_MESSAGES__)
