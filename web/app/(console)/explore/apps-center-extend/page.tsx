import { Navigate, useLocation } from 'react-router'
import AppListCenter from '@/app/components/explore/app-list-center-extend'

export default function AppsCenter() {
  const { pathname, search, hash } = useLocation()
  const params = new URLSearchParams(search)
  const tokens = ['access_token', 'refresh_token', 'csrf_token', 'console_token']
  if (tokens.some((key) => params.has(key))) {
    for (const key of tokens) params.delete(key)
    return <Navigate replace to={{ pathname, search: params.toString(), hash }} />
  }
  return <AppListCenter />
}
