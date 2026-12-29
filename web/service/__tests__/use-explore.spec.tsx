import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { renderHook, waitFor } from '@testing-library/react'
import { consoleQuery } from '@/service/console'
import { useInstalledAppList } from '@/service/use-explore'

describe('useInstalledAppList cache boundary', () => {
  afterEach(() => vi.unstubAllGlobals())

  const setup = (response: Record<string, unknown>) => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify(response), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      ),
    )
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    )
    return { client, ...renderHook(() => useInstalledAppList(), { wrapper }) }
  }

  it('preserves backend usage order and validates before storing the adapted result', async () => {
    const rows = ['most-used', 'less-used'].map((id, index) => ({
      app_id: id,
      installed_id: `installed-${id}`,
      category: 'Writing',
      description: '',
      app: { id, name: id, mode: 'chat' },
      position: 10 - index,
    }))
    const { client, result } = setup({ categories: ['Writing'], recommended_apps: rows })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(result.current.data?.allList.map((app) => app.app_id)).toEqual([
      'most-used',
      'less-used',
    ])
    expect(
      client.getQueryData([...consoleQuery.installed.apps.get.queryKey(), 'app-center']),
    ).toEqual(result.current.data)
    expect(client.getQueryData(consoleQuery.installed.apps.get.queryKey())).toBeUndefined()
  })

  it('rejects malformed rows before they enter the raw query cache', async () => {
    const { client, result } = setup({ categories: [], recommended_apps: [{ app_id: 'broken' }] })
    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(result.current.data).toBeUndefined()
    const queries = client.getQueryCache().getAll()
    expect(queries).toHaveLength(1)
    expect(queries[0]?.state.data).toBeUndefined()
    expect(queries[0]?.state.status).toBe('error')
  })
})
