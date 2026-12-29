import {
  clearOAuthRegistrationSignal,
  readOAuthRegistrationSignal,
} from '../components/base/amplitude/registration-session-state'
import { createAppRouter } from '../routes/router'

const createBrowserRouter = vi.hoisted(() => vi.fn((): string => window.location.search))
// boundary: the real router would start loading the landing page.
vi.mock('react-router', async (importOriginal) => ({
  ...(await importOriginal<typeof import('react-router')>()),
  createBrowserRouter,
}))

it('keeps navigation out of registration storage and removes OAuth credentials before routing', () => {
  window.history.replaceState(
    null,
    '',
    '/apps?oauth_new_user=true&tab=all&id_token=synthetic&utm_source=blog',
  )
  onTestFinished(() => {
    clearOAuthRegistrationSignal()
    window.history.replaceState(null, '', '/')
  })

  createAppRouter()

  expect(createBrowserRouter).toHaveReturnedWith('?tab=all&utm_source=blog')
  expect([...new URLSearchParams(readOAuthRegistrationSignal() ?? '')]).toEqual([
    ['utm_source', 'blog'],
  ])
})

it.each(['casdoor-result', 'casdoor-logout'])('keeps %s out of registration storage', (page) => {
  const query = '?handoff=synthetic&oauth_new_user=true&utm_source=synthetic'
  window.history.replaceState(null, '', `/portal/signin/${page}${query}`)
  onTestFinished(() => {
    clearOAuthRegistrationSignal()
    window.history.replaceState(null, '', '/')
  })

  createAppRouter()

  expect(readOAuthRegistrationSignal()).toBeFalsy()
  expect(window.location.search).toBe(query)
})
