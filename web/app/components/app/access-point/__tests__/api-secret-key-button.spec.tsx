import type { ReactElement } from 'react'
import { act, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { consoleQuery } from '@/service/console'
import { createConsoleQueryClient } from '@/test/console/query-data'
import { renderWithConsoleQuery } from '@/test/console/render'
import { createDeferred } from '@/test/deferred'
import { ApiSecretKeyButton } from '../built-in-access-points/api-secret-key-button'
import { EnvironmentApiKeyButton } from '../deployed-environment-access-points/environment-api-key-button'

const appApiKeys = {
  data: [
    {
      id: 'key-1',
      description: '',
      accumulated_quota: 100,
      day_limit_quota: -1,
      month_limit_quota: 50,
      day_used_quota: 2,
      month_used_quota: 20,
      token: 'app-alpha-secret-0001',
      type: 'app',
      created_at: 1,
      last_used_at: 1,
      dataset_ids: [],
      knowledge_space_ids: [],
    },
    {
      id: 'key-2',
      description: '',
      accumulated_quota: 0,
      day_limit_quota: -1,
      month_limit_quota: -1,
      day_used_quota: 0,
      month_used_quota: 0,
      token: 'app-beta-secret-0002',
      type: 'app',
      created_at: 2,
      last_used_at: 2,
      dataset_ids: [],
      knowledge_space_ids: [],
    },
  ],
}

const render = (ui: ReactElement, seedKeys = true) => {
  const queryClient = createConsoleQueryClient()
  if (seedKeys)
    queryClient.setQueryData(
      consoleQuery.apps.byResourceId.apiKeys.get.queryKey({
        input: { params: { resource_id: 'app-1' } },
      }),
      appApiKeys,
    )
  return renderWithConsoleQuery(ui, { queryClient })
}

const { request, createKey, updateKey } = vi.hoisted(() => ({
  request: vi.fn(),
  createKey: vi.fn(),
  updateKey: vi.fn(),
}))

vi.mock('@/service/console/browser', () => ({
  consoleBrowserLink: {
    call: async (path: string[], input: unknown) => {
      if (path.join('.') === 'apps.byResourceId.apiKeys.post') return createKey(input)
      if (path.join('.') === 'apps.byResourceId.apiKeys.put') return updateKey(input)
      request(path)
      if (path.join('.') === 'apps.byResourceId.apiKeys.get') return appApiKeys
      if (path.join('.') === 'enterprise.appDeploy.accessService.listEnvironmentApiKeys')
        return { data: [{ id: 'environment-key', token: 'env-secret-0001', created_at: 1 }] }
      throw new Error(`Unexpected API call: ${path.join('.')}`)
    },
  },
}))

describe('ApiSecretKeyButton', () => {
  beforeEach(() => {
    createKey
      .mockReset()
      .mockResolvedValue({ ...appApiKeys.data[0], id: 'created', token: 'created-once' })
    updateKey.mockReset().mockResolvedValue(appApiKeys.data[0])
  })

  async function openKeys(user: ReturnType<typeof userEvent.setup>) {
    render(<ApiSecretKeyButton appId="app-1" canManage />)
    await user.click(screen.getByRole('button', { name: 'appApi.apiKeyModal.apiSecretKey 2' }))
    await screen.findByRole('cell', { name: 'app-a...0001' })
  }

  it('preserves the daily and monthly limits on edit and keeps the draft for retry', async () => {
    const user = userEvent.setup()
    updateKey.mockRejectedValueOnce(new Error('Update failed'))
    await openKeys(user)
    expect(screen.getByRole('cell', { name: '100' })).toBeVisible()
    expect(screen.getByRole('cell', { name: '2 / extend.apiKeyModal.noLimit' })).toBeVisible()
    expect(screen.getByRole('cell', { name: '20 / 50' })).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'common.operation.edit app-a...0001' }))
    const description = await screen.findByRole('textbox', {
      name: 'extend.apiKeyModal.descriptionPlaceholder',
    })
    await user.type(description, 'Support')
    await user.click(screen.getByRole('button', { name: 'common.operation.save' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('common.api.actionFailed')
    expect(description).toHaveValue('Support')
    await user.click(screen.getByRole('button', { name: 'common.operation.save' }))
    await waitFor(() => expect(updateKey).toHaveBeenCalledTimes(2))
    expect(updateKey).toHaveBeenLastCalledWith({
      params: { resource_id: 'app-1' },
      body: { id: 'key-1', description: 'Support', day_limit_quota: -1, month_limit_quota: 50 },
    })
    await waitFor(() => expect(description).not.toBeInTheDocument())
  })

  it('creates a described app key with explicit finite limits', async () => {
    const user = userEvent.setup()
    await openKeys(user)
    await user.click(screen.getByText('appApi.apiKeyModal.createNewSecretKey'))
    await user.type(
      screen.getByRole('textbox', { name: 'extend.apiKeyModal.descriptionPlaceholder' }),
      'Production',
    )
    const day = screen.getByRole('textbox', { name: 'extend.apiKeyModal.dayLimitItemName' })
    const month = screen.getByRole('textbox', { name: 'extend.apiKeyModal.monthLimitItemName' })
    await user.clear(day)
    await user.type(day, '25')
    await user.clear(month)
    await user.type(month, '250')
    await user.click(screen.getByRole('button', { name: 'common.operation.create' }))
    await waitFor(() =>
      expect(createKey).toHaveBeenCalledWith({
        params: { resource_id: 'app-1' },
        body: { description: 'Production', day_limit_quota: 25, month_limit_quota: 250 },
      }),
    )
  })

  it('rejects negative fractional quotas and accepts zero after correction', async () => {
    const user = userEvent.setup()
    await openKeys(user)
    await user.click(screen.getByText('appApi.apiKeyModal.createNewSecretKey'))
    const day = screen.getByRole('textbox', { name: 'extend.apiKeyModal.dayLimitItemName' })
    await user.clear(day)
    await user.type(day, '-0.5')
    await user.click(screen.getByRole('button', { name: 'common.operation.create' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'extend.systemManage.quota.editDialog.invalidInput',
    )
    expect(createKey).not.toHaveBeenCalled()
    await user.clear(day)
    await user.type(day, '0')
    await user.click(screen.getByRole('button', { name: 'common.operation.create' }))
    await waitFor(() =>
      expect(createKey).toHaveBeenCalledWith({
        params: { resource_id: 'app-1' },
        body: { description: '', day_limit_quota: 0, month_limit_quota: -1 },
      }),
    )
  })

  it('prevents repeated creation and dismissal while a request is pending', async () => {
    const created = createDeferred<{ token: string }>()
    createKey.mockReturnValue(created.promise)
    const user = userEvent.setup()
    await openKeys(user)
    await user.click(screen.getByText('appApi.apiKeyModal.createNewSecretKey'))
    const create = screen.getByRole('button', { name: 'common.operation.create' })
    await user.click(create)
    await waitFor(() => expect(create).toHaveAttribute('aria-disabled', 'true'))
    await user.click(create)
    await user.keyboard('{Escape}')
    expect(
      screen.getByRole('textbox', { name: 'extend.apiKeyModal.descriptionPlaceholder' }),
    ).toBeDisabled()
    expect(createKey).toHaveBeenCalledTimes(1)
    await act(async () => created.resolve({ token: 'created-once' }))
    expect(
      await screen.findByRole('textbox', { name: 'appApi.apiKeyModal.secretKey' }),
    ).toHaveValue('created-once')
  })

  it('discards a cancelled creation draft and limits descriptions to the API maximum', async () => {
    const user = userEvent.setup()
    await openKeys(user)
    await user.click(screen.getByText('appApi.apiKeyModal.createNewSecretKey'))
    const description = screen.getByRole('textbox', {
      name: 'extend.apiKeyModal.descriptionPlaceholder',
    })
    await user.type(description, 'a'.repeat(51))
    expect(description).toHaveValue('a'.repeat(50))
    await user.click(screen.getByRole('button', { name: 'common.operation.close' }))
    await waitFor(() =>
      expect(
        screen.queryByRole('textbox', { name: 'extend.apiKeyModal.descriptionPlaceholder' }),
      ).not.toBeInTheDocument(),
    )
    await user.click(screen.getByText('appApi.apiKeyModal.createNewSecretKey'))
    expect(
      screen.getByRole('textbox', { name: 'extend.apiKeyModal.descriptionPlaceholder' }),
    ).toHaveValue('')
    expect(createKey).not.toHaveBeenCalled()
  })

  it('shows the current API key count and opens key management', async () => {
    const user = userEvent.setup()
    render(<ApiSecretKeyButton appId="app-1" canManage />)

    const button = screen.getByRole('button', {
      name: 'appApi.apiKeyModal.apiSecretKey 2',
    })
    expect(button).toBeEnabled()

    await user.click(button)

    expect(await screen.findByRole('cell', { name: 'app-a...0001' })).toBeVisible()
  })

  it('uses the environment API key count and opens environment-scoped key management', async () => {
    const user = userEvent.setup()
    render(
      <EnvironmentApiKeyButton appId="app-1" environmentId="staging" apiKeyCount={5} canManage />,
    )

    const button = screen.getByRole('button', {
      name: 'appApi.apiKeyModal.apiSecretKey 5',
    })
    expect(button).toBeEnabled()

    await user.click(button)

    expect(await screen.findByRole('cell', { name: 'env-s...0001' })).toBeVisible()
    expect(
      screen.queryByRole('columnheader', { name: /extend.apiKeyModal.dayLimit/ }),
    ).not.toBeInTheDocument()
  })

  it('keeps the current count visible when service access is disabled', () => {
    render(<ApiSecretKeyButton appId="app-1" canManage disabled />)

    expect(
      screen.getByRole('button', {
        name: 'appApi.apiKeyModal.apiSecretKey 2',
      }),
    ).toBeDisabled()
  })

  it('does not request API keys without management permission', () => {
    request.mockClear()
    render(<ApiSecretKeyButton appId="app-1" canManage={false} />, false)

    expect(
      screen.getByRole('button', {
        name: 'appApi.apiKeyModal.apiSecretKey 0',
      }),
    ).toBeDisabled()
    expect(request).not.toHaveBeenCalled()
  })
})
