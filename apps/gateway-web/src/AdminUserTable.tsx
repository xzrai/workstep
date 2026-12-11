import { AdminEditUserDialog } from './AdminEditUserDialog'
import { UserInvitationButton } from './UserInvitationButton'
import { useState } from 'react'
import { AdminRecordTable } from './AdminRecordTable'
import { AdminSelectAll, loginUsername, useAdminSelection } from './AdminSelection'
import { AdminBulkActionDialog } from './AdminBulkActionDialog'
import type { BulkAction } from './AdminBulkActionDialog'
import { AdminUserActionDialog } from './AdminUserActionDialog'
import { AdminRowMenu } from './AdminRowMenu'
import type { AdminUser } from './AdminUsersPage'

const sources: Record<string,string> = {local:'自主注册',admin_created:'管理员创建',directory_sync:'组织同步',github: 'GitHub', google: 'Google', dingtalk:'钉钉',wecom:'企业微信',feishu:'飞书',lark:'Lark'}
const bulkVerbs = { approve: '批准', enable: '启用', disable: '停用', delete: '删除', restore: '恢复', purge: '彻底删除' }
type BulkKind = keyof typeof bulkVerbs
export function AdminUserTable({users, csrf, loading, resetKey, onRefresh, canViewAudit = false, loginSort, onSortLogin}: {
 users: AdminUser[]; csrf: string; loading: boolean; resetKey: unknown; onRefresh: () => void; canViewAudit?: boolean; loginSort?: 'asc' | 'desc'; onSortLogin?: () => void
}) {
 const selectable = users.filter(user=>!user.is_recovery).map(user=>user.id)
 const {selected, setSelected, toggle} = useAdminSelection(selectable, resetKey)
 const [bulk, setBulk] = useState<BulkAction|null>(null)
 const [single, setSingle] = useState<{user:AdminUser; kind:'approve'|'disable'}|null>(null)
 const [editing, setEditing] = useState<AdminUser|null>(null)
 const [unlink, setUnlink] = useState<BulkAction|null>(null)
 const [notice, setNotice] = useState('')
 const chosen = users.filter(user=>selected.includes(user.id))
 const blocked = loading || !chosen.length
 const allowed: Record<BulkKind, boolean> = {
  approve: !blocked && chosen.every(user => user.status === 'pending'),
  enable: !blocked && chosen.every(user => user.status === 'disabled'),
  disable: !blocked && chosen.every(user => user.status !== 'disabled' && user.status !== 'deleted'),
  delete: !blocked && chosen.length <= 100 && chosen.every(user => user.status !== 'deleted'),
  restore: !blocked && chosen.length <= 100 && chosen.every(user => user.status === 'deleted'),
  purge: !blocked && chosen.length <= 100 && chosen.every(user => user.status === 'deleted'),
 }
 const kinds: BulkKind[] = ['approve', 'enable', 'disable', 'delete']
 if (users.some(user => user.status === 'deleted')) kinds.push('restore', 'purge')
 const availableKinds = kinds.filter(kind => allowed[kind])
 function action(kind: BulkKind, ids = selected) {
  setNotice('')
  const verb = bulkVerbs[kind]
  setBulk({title:`批量${verb}用户`,label:`确认${verb}`,url:'/api/admin/users/bulk',
   body:{action:kind,user_ids:ids},password:['disable','delete','restore','purge'].includes(kind),
   message:`确认${verb}所选 ${ids.length} 位用户？${kind==='disable'?'这些用户的登录会话将立即失效。':kind==='delete'?'登录和现有会话将失效，历史记录保留，可在“已删除”列表恢复。':kind==='purge'?'账号及访问授权将永久删除，无法恢复。历史审计保留；同步不会重新创建该企业用户。':kind==='restore'?'恢复后为停用状态，请核对权限后再启用。':''}`})
 }
 return <>
  <div className="gateway-bulk-toolbar gateway-user-bulk-toolbar" aria-label="用户批量操作"><span>已选 {selected.length} 位用户</span>
   <div className="gateway-user-bulk-desktop">
    {kinds.map(kind => <button key={kind} type="button" disabled={!allowed[kind]} onClick={() => action(kind)}>批量{bulkVerbs[kind]}</button>)}
   </div>
   {availableKinds.length > 0 && <div className="gateway-user-bulk-menu">
    <AdminRowMenu label="批量操作" triggerLabel="批量操作">
     {availableKinds.map(kind => <button key={kind} type="button" onClick={() => action(kind)}>批量{bulkVerbs[kind]}</button>)}
    </AdminRowMenu>
   </div>}
   {!!selected.length && <button type="button" onClick={()=>setSelected([])}>取消选择</button>}
  </div>
  {notice && <p role="status">{notice}</p>}
  <AdminRecordTable busy={loading} columnSort={onSortLogin ? {index: 5, direction: loginSort === 'asc' ? 'ascending' : loginSort === 'desc' ? 'descending' : 'none'} : undefined} columns={[<AdminSelectAll ids={selectable} selected={selected} onChange={setSelected} disabled={loading}/>, '显示名', '登录用户名', '状态', '注册来源', onSortLogin ? <button type="button" className="gateway-table-sort" onClick={onSortLogin} aria-label={`按上次登录时间${loginSort === 'desc' ? '升' : '降'}序排序`}>上次登录时间<span aria-hidden="true">{loginSort === 'desc' ? '↓' : loginSort === 'asc' ? '↑' : '↕'}</span></button> : '上次登录时间', '第三方账号', '操作']}>
   {users.map(user=><tr key={user.id}>
    <td><input type="checkbox" className="gateway-table-checkbox" aria-label={`选择${user.display_name}`} checked={selected.includes(user.id)} disabled={loading || user.is_recovery} onChange={event=>toggle(user.id,event.target.checked)}/></td>
    <td><strong>{user.display_name}</strong></td>
    <td><span className="gateway-login-name" title={loginUsername(user) ?? (user.activation_pending ? '等待用户设置登录名' : '使用企业身份登录')}>{loginUsername(user) ?? (user.activation_pending ? '待设置' : '扫码登录')}</span></td>
    <td>{user.status==='pending'?'待审核':user.status==='disabled'?'已停用':user.status==='deleted'?'已删除':user.activation_pending?'待激活':'已启用'}</td>
    <td>{sources[user.registration_source] ?? user.registration_source}</td>
    <td>{user.last_login_at ? new Date(user.last_login_at).toLocaleString() : '暂无记录'}</td>
    <td>{user.social_accounts?.length ? <>
     <strong>{user.social_accounts.length} 个</strong>
     {user.social_accounts.map(account => <div className="gateway-row-actions" key={account.id}>
      <span>{sources[account.provider]} · {account.display_name}</span>
      {!user.is_recovery && user.status !== 'deleted' && <button type="button" disabled={loading || !csrf}
       aria-label={`解绑${user.display_name}的${sources[account.provider]}账号`}
       onClick={() => setUnlink({title:'解绑第三方账号', label:'确认解绑', password:true,
        message:`确认解绑「${user.display_name}」的 ${sources[account.provider]} 账号「${account.display_name}」？将撤销该平台的授权，通过它建立的网关会话将失效。`,
        url:`/api/admin/users/${encodeURIComponent(user.id)}/social-accounts/${encodeURIComponent(account.id)}/unlink`,
        body:{}, revokesGrant:true, conflictMessage:'请先为该用户配置其他可用的登录方式。'})}>解绑</button>}
     </div>)}</> : '未绑定'}</td>
    <td><div className="gateway-row-actions">
     {['active','pending'].includes(user.status) && !user.is_recovery && <UserInvitationButton userId={user.id} csrf={csrf} disabled={loading} />}
     {canViewAudit && <a className="gateway-action-link" href={`/admin/audit?user_id=${encodeURIComponent(user.id)}`} aria-label={`${user.display_name}的审计日志`}>审计日志</a>}
     {user.status!=='deleted' && !user.is_recovery && <button type="button" disabled={loading} onClick={()=>{setNotice('');setEditing(user)}}>编辑</button>}
     {user.status==='pending' && <button type="button" disabled={loading || user.is_recovery} onClick={()=>{setNotice('');setSingle({user,kind:'approve'})}}>批准</button>}
     {user.status==='deleted' ? <button type="button" disabled={loading || user.is_recovery} onClick={()=>action('restore',[user.id])}>恢复</button> : user.status==='disabled' ? <button type="button" disabled={loading || user.is_recovery} onClick={()=>action('enable',[user.id])}>启用</button>
      : <button type="button" disabled={loading || user.is_recovery} onClick={()=>{setNotice('');setSingle({user,kind:'disable'})}}>停用</button>}
     {user.status!=='deleted' && <button type="button" disabled={loading || user.is_recovery} onClick={()=>action('delete',[user.id])}>删除</button>}
     {user.status==='deleted' && <button type="button" disabled={loading || user.is_recovery} onClick={()=>action('purge',[user.id])}>彻底删除</button>}
     {user.is_recovery && <span className="gateway-person-note">受保护账号</span>}
    </div></td>
   </tr>)}
  </AdminRecordTable>
  {unlink && <AdminBulkActionDialog action={unlink} csrf={csrf} onClose={()=>setUnlink(null)} onDone={()=>{setUnlink(null);onRefresh()}}/>}
  {editing && <AdminEditUserDialog user={editing} csrf={csrf} onClose={()=>setEditing(null)} onSaved={()=>{setEditing(null);setNotice('用户资料已保存。');onRefresh()}}/>}
  {bulk && <AdminBulkActionDialog action={bulk} csrf={csrf} onClose={()=>setBulk(null)} onDone={()=>{
   setNotice('所选用户操作成功。');setBulk(null);setSelected([]);onRefresh()
  }}/>}
  {single && <AdminUserActionDialog user={single.user} action={single.kind} csrf={csrf} onClose={()=>setSingle(null)} onComplete={()=>{setSingle(null);setSelected([]);onRefresh()}}/>}
 </>
}
