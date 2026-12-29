import { focusManager, onlineManager } from '@tanstack/react-query'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { StrictMode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import en from '@/i18n/locales/en-US/extend.json'
import { TestRequest } from '@/test/request'

const handoff = 'A'.repeat(43)
const path = '/portal/signin/casdoor-result'
const sensitive = 'synthetic-private@example.test'
const copy = (key: keyof typeof en) => en[key]
const response = (body: unknown) =>
  new Response(JSON.stringify(body), { headers: { 'content-type': 'application/json' } })

async function loadFeatureWithRejectedTransport() {
  vi.resetModules()
  vi.doMock('@/config', async (importOriginal) => ({
    ...(await importOriginal<typeof import('@/config')>()),
    API_PREFIX: '/console/api',
  }))
  vi.doMock('@/utils/var', async (importOriginal) => ({
    ...(await importOriginal<typeof import('@/utils/var')>()),
    basePath: '/portal',
  }))
  vi.doMock('@/utils/client', () => ({ isClient: true, isServer: false }))
  vi.doMock('react-i18next', async () => {
    const { createReactI18nextMock } = await import('@/test/i18n-mock')
    return createReactI18nextMock(en)
  })
  vi.doMock('@/service/refresh-token', () => ({ refreshAccessTokenOrReLogin: vi.fn() }))
  // boundary: a request can fail before the transport reaches fetch.
  const { consoleBrowserLink } = await import('@/service/console/browser')
  const dispatchCalls = vi
    .spyOn(consoleBrowserLink, 'call')
    .mockRejectedValue(new Error(`synthetic transport failure ${sensitive}`))
  const feature = await import('..')
  return { ...feature, dispatchCalls }
}

function setURL(url: string) {
  window.history.replaceState(null, '', url)
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.stubGlobal('Request', TestRequest)
  setURL(`${path}?handoff=${handoff}`)
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  for (const name of [
    '@/config',
    '@/utils/var',
    '@/utils/client',
    'react-i18next',
    '@/service/refresh-token',
  ])
    vi.doUnmock(name)
  focusManager.setFocused(undefined)
  onlineManager.setOnline(true)
})

describe('independent one-use Casdoor sign-in result behavior', () => {
  it('keeps an pre-dispatch failure private and does not replay it under StrictMode', async () => {
    const fetch = vi.spyOn(globalThis, 'fetch').mockResolvedValue(response({}))
    const log = vi.spyOn(console, 'error').mockImplementation(() => {})
    const { CasdoorSigninResult, dispatchCalls } = await loadFeatureWithRejectedTransport()
    const view = render(
      <StrictMode>
        <CasdoorSigninResult />
      </StrictMode>,
    )

    expect(await screen.findByRole('alert')).toHaveTextContent(copy('casdoorSigninResult.generic'))
    expect(screen.queryByText(new RegExp(sensitive))).not.toBeInTheDocument()
    expect(dispatchCalls).toHaveBeenCalledTimes(1)
    expect(fetch).not.toHaveBeenCalled()
    expect(log).not.toHaveBeenCalled()

    view.rerender(
      <StrictMode>
        <CasdoorSigninResult />
      </StrictMode>,
    )
    await waitFor(() =>
      expect(screen.getByRole('alert')).toHaveTextContent(copy('casdoorSigninResult.generic')),
    )
    focusManager.setFocused(false)
    focusManager.setFocused(true)
    onlineManager.setOnline(false)
    onlineManager.setOnline(true)

    expect(dispatchCalls).toHaveBeenCalledTimes(1)
    expect(fetch).not.toHaveBeenCalled()
    expect(screen.queryByText(new RegExp(sensitive))).not.toBeInTheDocument()
    expect(log).not.toHaveBeenCalled()
  })

  it('keeps sensitive callback query and fragment data out of the expired state and fixed recovery link', async () => {
    setURL(
      `${path}?handoff=${handoff}&code=authorization_pending&correlation_id=12345678-abcd-4123-8123-123456789abc&email=${encodeURIComponent(sensitive)}#${encodeURIComponent(sensitive)}`,
    )
    const fetch = vi.spyOn(globalThis, 'fetch').mockResolvedValue(response({}))
    const { CasdoorSigninResult, dispatchCalls } = await loadFeatureWithRejectedTransport()
    render(<CasdoorSigninResult />)

    expect(await screen.findByRole('alert')).toHaveTextContent(copy('casdoorSigninResult.expired'))
    expect(screen.queryByText(new RegExp(sensitive))).not.toBeInTheDocument()
    expect(screen.queryByText(/12345678-abcd-4123-8123-123456789abc/)).not.toBeInTheDocument()
    expect(
      screen.getByRole('link', { name: copy('casdoorSigninResult.freshSignin') }),
    ).toHaveAttribute('href', '/portal/signin')
    expect(dispatchCalls).not.toHaveBeenCalled()
    expect(fetch).not.toHaveBeenCalled()
  })
})
