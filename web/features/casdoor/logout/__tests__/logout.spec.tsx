import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import AccountMenu from '@/app/components/header/account-menu'
import { createAccountProfileQueryClient } from '@/test/console/account-profile'
import { renderWithConsoleQuery as renderWithoutRouter } from '@/test/console/query-data'
import { createRouterTestRenderer, createTestNavigation } from '@/test/navigation'

const { transport, legacyPost, resetUser, events } = vi.hoisted(() => ({
  transport: vi.fn(),
  legacyPost: vi.fn(),
  resetUser: vi.fn(),
  events: [] as string[],
}))
vi.mock('@/service/base', () => ({ request: transport, post: legacyPost, get: vi.fn() }))
vi.mock('@/config', async (original) => ({
  ...(await original<typeof import('@/config')>()),
  API_PREFIX: 'https://console.example/console/api',
}))
vi.mock('@/utils/client', () => ({ isClient: true, isServer: false }))
vi.mock('@/app/components/base/amplitude/utils', () => ({ resetUser }))
vi.mock('nuqs', async (importOriginal) => ({
  ...(await importOriginal<typeof import('nuqs')>()),
  useQueryState: () => [null, vi.fn()],
}))

const navigation = createTestNavigation({ url: '/apps' })
const renderWithConsoleQuery = createRouterTestRenderer(renderWithoutRouter, navigation)
const local = `/console/api/auth/casdoor/logout/${'A'.repeat(43)}`
let reply: unknown
let failed: boolean
function response(value: unknown, status = 200) {
  return new Response(JSON.stringify(value), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  events.length = 0
  failed = false
  reply = {
    result: 'success',
    casdoor_logout: { status: 'handoff_ready', handoff: { handoff_path: local } },
  }
  resetUser.mockImplementation(() => events.push('reset'))
  transport.mockImplementation(async (_url, _init, options) => {
    const path = new URL(options.request.url).pathname
    if (path.endsWith('/logout')) {
      events.push('local')
      return response(reply, failed ? 500 : 200)
    }
    if (path.endsWith('/auth/casdoor/session'))
      return response({ source: 'local_only', verified: false, rp_logout_available: false })
    return response({ code: 'unauthorized', message: 'Unavailable' }, 401)
  })
})

async function logout() {
  const client = createAccountProfileQueryClient({
    id: '11111111-1111-4111-8111-111111111111',
    name: 'Current User',
    email: 'current@example.test',
    avatar_url: '',
  })
  client.setQueryData(['previous-account-secret'], 'private')
  const clear = client.clear.bind(client)
  vi.spyOn(client, 'clear').mockImplementation(() => {
    events.push('cache')
    clear()
  })
  const replace = vi.spyOn(window.location, 'replace').mockImplementation((url) => {
    expect(client.getQueryData(['previous-account-secret'])).toBeUndefined()
    events.push(url === '/signin' ? 'signin' : 'handoff')
  })
  renderWithConsoleQuery(
    <AccountMenu
      trigger={({ ariaLabel }) => (
        <button type="button" aria-label={ariaLabel}>
          Account
        </button>
      )}
    />,
    { queryClient: client, features: { education: { enabled: false } } },
  )
  const user = userEvent.setup()
  await user.click(screen.getByRole('button', { name: 'accountSettings.account.account' }))
  await user.click(await screen.findByText('common.userProfile.logout'))
  await waitFor(() =>
    expect(
      transport.mock.calls.some(
        ([, , options]) =>
          new URL(options.request.url).pathname.endsWith('/logout') &&
          options.request.method === 'POST',
      ),
    ).toBe(true),
  )
  return { client, replace }
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('Original logout owner with RP navigation', () => {
  it('clears the real QueryClient before the sole Header navigation to a local handoff', async () => {
    const { replace, client } = await logout()
    await waitFor(() =>
      expect(replace).toHaveBeenCalledExactlyOnceWith(`https://console.example${local}`),
    )
    expect(events).toEqual(['local', 'reset', 'cache', 'handoff'])
    expect(client.getQueryData(['previous-account-secret'])).toBeUndefined()
    expect(navigation.router.push).not.toHaveBeenCalled()
    expect(legacyPost).not.toHaveBeenCalled()
  })

  it.each([
    { result: 'success' },
    { result: 'success', casdoor_logout: { status: 'local_only', handoff: null } },
    {
      result: 'success',
      casdoor_logout: { status: 'local_only', handoff: { handoff_path: local } },
    },
    {
      result: 'success',
      casdoor_logout: {
        status: 'handoff_ready',
        handoff: { handoff_path: 'https://op.example/logout' },
      },
    },
    { result: 'success', casdoor_logout: { status: 'handoff_ready', handoff: null } },
  ])('preserves successful original local/other-provider sign-out for %j', async (value) => {
    reply = value
    const { replace, client } = await logout()
    await waitFor(() => expect(replace).toHaveBeenCalledExactlyOnceWith('/signin'))
    expect(events).toEqual(['local', 'reset', 'cache', 'signin'])
    expect(client.getQueryData(['previous-account-secret'])).toBeUndefined()
    expect(navigation.router.push).not.toHaveBeenCalled()
  })

  it('preserves local state and performs no navigation when the original logout fails', async () => {
    failed = true
    const { replace, client } = await logout()
    await waitFor(() => expect(events).toEqual(['local']))
    expect(client.getQueryData(['previous-account-secret'])).toBe('private')
    expect(replace).not.toHaveBeenCalled()
    expect(navigation.router.push).not.toHaveBeenCalled()
    expect(resetUser).not.toHaveBeenCalled()
  })
})
