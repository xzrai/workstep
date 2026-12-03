export function scanFailureMessage(value: string | null, t = (zh: string, _en: string) => zh): string {
  switch (value) {
    case 'cancelled': return t('扫码登录已取消，可重新扫码或使用密码登录。', 'Sign-in was cancelled. Try again.')
    case 'expired': return t('扫码登录已过期，请重新扫码。', 'Sign-in expired. Please try again.')
    case 'unavailable': return t('身份源暂时不可用，请稍后重试或使用密码登录。', 'Identity provider unavailable. Try again later.')
    case 'name_conflict': return t('存在多个同显示名账号，无法自动关联，请联系管理员处理。', 'Multiple accounts match. Contact your administrator.')
    case 'denied': return t('此企业身份无法登录，请联系管理员或使用密码登录。', 'Access denied. Contact your administrator.')
    default: return ''
  }
}
