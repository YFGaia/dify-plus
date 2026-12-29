import { beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { fetchOpenInstalledAppList } from './explore'

const mockOpenInstalledAppsGet = vi.hoisted(() => vi.fn())
const mockInstalledAppsGet = vi.hoisted(() => vi.fn())

vi.mock('@/service/console', () => ({
  consoleClient: {
    installed: { apps: { get: mockOpenInstalledAppsGet } },
    installedApps: { get: mockInstalledAppsGet },
  },
}))

const installedRow = {
  app_id: 'source-app',
  installed_id: 'installed-app',
  category: 'Writing',
  description: 'Write reports',
  app: { id: 'installed-app', name: 'Writer', mode: 'chat', icon_type: 'emoji' },
}

describe('fork installed app response', () => {
  beforeEach(() => vi.resetAllMocks())

  it('adapts singular categories and nullable display fields while preserving installed identity', async () => {
    mockOpenInstalledAppsGet.mockResolvedValue({
      categories: ['Writing'],
      recommended_apps: [
        { ...installedRow, description: null, app: { ...installedRow.app, icon: null } },
      ],
    })
    await expect(fetchOpenInstalledAppList()).resolves.toMatchObject({
      categories: ['Writing'],
      recommended_apps: [
        {
          app_id: 'source-app',
          installed_id: 'installed-app',
          category: 'Writing',
          categories: ['Writing'],
          description: '',
          app: { id: 'installed-app', icon: '' },
        },
      ],
    })
    expect(mockOpenInstalledAppsGet).toHaveBeenCalledOnce()
    expect(mockInstalledAppsGet).not.toHaveBeenCalled()
  })

  it.each([
    { installed_apps: [] },
    { categories: [], recommended_apps: null },
    { categories: [42], recommended_apps: [] },
    ...[
      { app_id: '' },
      { installed_id: '  ' },
      { category: ['Writing'] },
      { app: null },
      { app: { ...installedRow.app, name: 123 } },
      { description: {} },
      { position: '1' },
    ].map((invalid) => ({ categories: [], recommended_apps: [{ ...installedRow, ...invalid }] })),
  ])('rejects malformed installed data: %j', async (response) => {
    mockOpenInstalledAppsGet.mockResolvedValue(response)
    await expect(fetchOpenInstalledAppList()).rejects.toThrow()
  })

  it('propagates API failures', async () => {
    mockOpenInstalledAppsGet.mockRejectedValue(new Error('Service unavailable'))
    await expect(fetchOpenInstalledAppList()).rejects.toThrow('Service unavailable')
  })
})
