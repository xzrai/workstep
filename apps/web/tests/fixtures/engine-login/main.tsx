import { createRoot } from 'react-dom/client'
import EngineSettingsPanel from '../../../src/components/EngineSettingsPanel'
import { engineApi, type EngineInfo, type EngineLoginState } from '../../../src/api/engine'
import { I18nProvider, useLocaleStore } from '../../../src/i18n'
import '../../../src/index.css'
import '../../../src/mobile.css'

useLocaleStore.getState().setLocale('zh-CN')
let state: EngineLoginState | null = null
const submissions: string[] = []
const engineId = new URLSearchParams(location.search).get('engine') || 'antigravity'
const existingAuth = new URLSearchParams(location.search).has('authenticated')
const completedLogin = new URLSearchParams(location.search).has('completed')
const savedProvider = new URLSearchParams(location.search).has('saved_supplier') ? 'supplier' : ''
const withMethods = new URLSearchParams(location.search).has('methods')
const nativeMethods = withMethods ? [
  {id:'external',name:'Google / GitHub',description:null},
  {id:'internal',name:'微信',description:null},
  {id:'iOA',name:'Login with iOA',description:null},
] : []
engineApi.list = async () => ({ engines:[{
  id:engineId, name:engineId, installed:true, configured:true, verified:false, enabled:true,
  supports_login:true, supports_quota_login:engineId === 'codebuddy', mode:'acp', provider_protocols:[], supports_coordinator:true,
  config:engineId === 'codebuddy' ? {fields:[],step_fields:[],values:{},secrets:{}} :
    {fields:[{key:'provider_id',label:'供应商',type:'select',required:false,
    placeholder:'沿用引擎本机配置',help:'',default:'',sensitive:false,confirm_values:[],
    options:[{value:'supplier',label:'指定供应商'}]}],step_fields:[],values:{provider_id:savedProvider},secrets:{}},
} as unknown as EngineInfo] })
engineApi.executionConfig = async () => ({ engine:'antigravity',resolved_engine:'antigravity' })
let supplierReads = 0
engineApi.models = async (_engine, provider, refresh) => {
  const id = provider === 'supplier'
    ? (refresh ? `supplier-model-${++supplierReads}` : 'cached-supplier-model')
    : 'fixture-model'
  return { engine_id:engineId, models:[{id,label:id}], default_model:'', error:null }
}
engineApi.loginStatus = async () => state || (existingAuth ? {
  id:completedLogin ? 'previous-login' : '',phase:completedLogin ? 'succeeded' : 'idle',authenticated:true,login_method:'native',
  authorization_url:null,error:null,methods:nativeMethods,account_name:existingAuth ? 'tester' : null,
} : (withMethods ? {id:'',phase:'idle',authenticated:false,authorization_url:null,error:null,methods:nativeMethods} : null))
engineApi.startLogin = async () => state = ['antigravity','claude','claude_agent_sdk'].includes(engineId) || engineId === 'codebuddy'
    ? {id:'fixture',phase:'waiting_code',authorization_url:['antigravity','codebuddy'].includes(engineId)
      ? 'https://accounts.google.com/o/oauth2/auth?state=fixture' : 'https://claude.ai/oauth/authorize?state=fixture',error:null}
  : {id:'fixture',phase:'waiting_browser',authorization_url:'https://auth.openai.com/codex/device',verification_code:'ABCD-1234',error:null}
engineApi.submitLoginCode = async (_engine, _id, code) => {
  submissions.push(code)
  return state = {id:'fixture',phase:'submitting',authorization_url:null,error:null}
}
engineApi.cancelLogin = async () => state = {id:'fixture',phase:'cancelled',authorization_url:null,error:null}
Object.assign(window, { engineLoginFixture:{
  succeed: () => { state = {id:'fixture',phase:'succeeded',authorization_url:null,error:null} },
  fail: () => { state = {id:'fixture',phase:'failed',authorization_url:null,error:'login_timeout'} },
  submissions: () => submissions,
} })
createRoot(document.getElementById('root')!).render(<I18nProvider>
  <EngineSettingsPanel hidden={false} refreshRevision={0} preferredProviderProtocol="" />
</I18nProvider>)
