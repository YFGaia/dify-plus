import { parseLogoutDestination } from './logout/navigation'

// Account deletion and authorization flows need their own local return URL.
export function casdoorLogoutHandoff(response: unknown, redirectTo: string) {
  return redirectTo === '/signin' ? parseLogoutDestination(response) : null
}
