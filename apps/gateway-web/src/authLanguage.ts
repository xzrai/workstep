import { createContext, useContext } from 'react'

export const AuthLanguage = createContext<'zh' | 'en'>('zh')
export function useAuthText() {
 const english = useContext(AuthLanguage) === 'en'
 return (zh: string, en: string) => english ? en : zh
}
