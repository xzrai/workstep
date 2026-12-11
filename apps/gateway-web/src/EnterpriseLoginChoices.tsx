import { useAuthText } from './authLanguage'
import { EnterpriseLoginIcon } from './EnterpriseLoginIcon'
import { enterpriseProviderName, isSocialProvider, type EnterpriseProvider } from './enterpriseProviders'
export type EnterpriseSource={id:string;provider:EnterpriseProvider}
export function EnterpriseLoginChoices({sources,passwordEnabled,busy=false,onSelect}: {
 sources:EnterpriseSource[];passwordEnabled:boolean;busy?:boolean;onSelect:(id:string)=>void
}) {
 const t = useAuthText()
 const names = { github: 'GitHub', google: 'Google', dingtalk: 'DingTalk', wecom: 'WeCom', feishu: 'Feishu', lark: 'Lark' }
 if(!sources.length)return null
 return <div className={`gateway-auth-external${passwordEnabled?'':' gateway-auth-external--only'}`}>
  {sources.map(source=><button className="gateway-enterprise-login" key={source.id} type="button" disabled={busy}
   aria-label={t(enterpriseProviderName(source.provider) + (isSocialProvider(source.provider) ? '登录' : '扫码登录'), 'Sign in with ' + names[source.provider])} onClick={()=>onSelect(source.id)}>
   <EnterpriseLoginIcon provider={source.provider}/><span>{t(enterpriseProviderName(source.provider) + (isSocialProvider(source.provider) ? ' 登录' : ''), names[source.provider])}</span>
  </button>)}
 </div>
}
