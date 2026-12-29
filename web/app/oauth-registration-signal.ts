import { isEndUserSignIn } from './routes/auth/signin/utils/end-user-login'
import {
  ATTRIBUTION_KEYS,
  clearOAuthRegistrationSignal,
  storeOAuthRegistrationSignal,
} from './components/base/amplitude/registration-session-state'

const OAUTH_NEW_USER_PARAM = 'oauth_new_user'

/**
 * The OAuth callback says in the landing URL whether it created an account. Runs before the router
 * is created, so that no page, loader or link sees the marker. The page reports the registration,
 * because the analytics scripts only run once it is on screen, and a reload may come before that.
 */
export function captureOAuthRegistrationSignal() {
  const url = new URL(window.location.href)
  const marker = url.searchParams.get(OAUTH_NEW_USER_PARAM)
  if (marker === null) return

  url.searchParams.delete(OAUTH_NEW_USER_PARAM)
  url.searchParams.delete('id_token')
  if (marker === 'true') {
    // Keep provider credentials and navigation parameters out of registration storage.
    const signal = new URLSearchParams()
    for (const key of ATTRIBUTION_KEYS) {
      const value = url.searchParams.get(key)
      if (value !== null) signal.set(key, value)
    }
    if (isEndUserSignIn(url.searchParams)) signal.set('mode', 'end_user')
    storeOAuthRegistrationSignal(signal.toString())
  } else clearOAuthRegistrationSignal()
  window.history.replaceState(window.history.state, '', url)
}
