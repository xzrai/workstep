export function scanFailureMessage(value: string | null, t = (zh: string, _en: string) => zh): string {
  switch (value) {
    case 'cancelled': return t('扫码登录已取消，可重新扫码或使用密码登录。', 'Sign-in was cancelled. Try again.')
    case 'expired': return t('扫码登录已过期，请重新扫码。', 'Sign-in expired. Please try again.')
    case 'unavailable': return t('身份源暂时不可用，请稍后重试或使用密码登录。', 'Identity provider unavailable. Try again later.')
    case 'name_conflict': return t('存在多个同显示名账号，无法自动关联，请联系管理员处理。', 'Multiple accounts match. Contact your administrator.')
    case 'unbound_registration_closed': return t('此第三方账号尚未绑定，当前未开放注册。已有 WorkStep 账号？请用其他方式登录后，在用户中心绑定。', 'This sign-in account is not linked, and registration is closed. If you already have a WorkStep account, sign in another way and link it in the account center.')
    case 'denied': return t('此账号无法登录，请联系管理员。', 'Access denied. Contact your administrator.')
    default: return ''
  }
}
