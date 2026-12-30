import type { ResourcePolicyDetailResponse } from '@dify/contracts/api/console/resource-access-extend/types.gen'
import type { ConsoleClient } from '@/service/console'
import { ORPCError } from '@orpc/client'
import { act, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { seedAppDetail } from '@/test/console/query-data'
import { renderWithConsoleQuery } from '@/test/console/render'
import { createDeferred } from '@/test/deferred'
import { createAppDetailFixture } from '@/test/fixtures/app'
import { createTestQueryClient } from '@/test/query-client'
import { PlusAppAccessPage, PlusSettings } from '..'
import AppAccessConfigPage from '../..'

type Apps = ConsoleClient['resourceAccessExtend']['apps']
const api = vi.hoisted(() => ({
  list: vi.fn<Apps['get']>(),
  get: vi.fn<Apps['byAppId']['get']>(),
  preview: vi.fn<Apps['byAppId']['preview']['post']>(),
  save: vi.fn<Apps['byAppId']['put']>(),
  restore: vi.fn<Apps['byAppId']['restore']['post']>(),
}))

vi.mock('@/service/console', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/service/console')>()
  const { withConsoleResponses } = await import('@/test/console/service-responses')
  return {
    ...actual,
    consoleQuery: withConsoleResponses(actual.consoleQuery, {
      'resourceAccessExtend.apps.get': api.list,
      'resourceAccessExtend.apps.byAppId.get': api.get,
      'resourceAccessExtend.apps.byAppId.preview.post': api.preview,
      'resourceAccessExtend.apps.byAppId.put': api.save,
      'resourceAccessExtend.apps.byAppId.restore.post': api.restore,
    }),
  }
})

const reviewer = {
  name: 'Leo',
  account_id: 'leo',
  role: 'normal',
  template: null,
  actions: ['use'],
  ceiling: ['use'],
} satisfies ResourcePolicyDetailResponse['members'][number]
const policy: ResourcePolicyDetailResponse = {
  scope_hash: 'b'.repeat(64),
  workspace_id: 'team',
  app_id: 'app',
  name: 'Writer',
  state: 'shadow',
  mode: 'selected',
  revision: 1,
  last_request_id: null,
  blockers: [],
  history: [],
  templates: [{ template: 'publisher', actions: ['view', 'publish'] }],
  members: [reviewer],
}
const previewResult = {
  preview_hash: 'a'.repeat(64),
  blockers: [],
  changes: [
    { account_id: 'leo', before: ['use' as const], after: [], blocked: ['publish' as const] },
  ],
}
const clients: ReturnType<typeof createTestQueryClient>[] = []

function setup(page = <PlusAppAccessPage appId="app" />, role: 'owner' | 'normal' = 'owner') {
  const queryClient = createTestQueryClient()
  clients.push(queryClient)
  if (page.type === AppAccessConfigPage)
    seedAppDetail(queryClient, createAppDetailFixture({ id: 'app', permission_keys: [] }))
  return renderWithConsoleQuery(page, {
    queryClient,
    currentWorkspace: { id: 'team', role },
    systemFeatures: { deployment_edition: 'COMMUNITY', rbac_enabled: false },
  })
}

const previewButton = () => screen.findByRole('button', { name: 'permission.level.preview' })
const saveButton = () => screen.findByRole('button', { name: /common.operation.confirm/ })

describe('Local application access', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    api.list.mockResolvedValue({
      workspace_id: 'team',
      templates: policy.templates,
      items: [{ app_id: 'app', name: 'Writer' }],
    })
    api.get.mockResolvedValue(policy)
    api.preview.mockResolvedValue(previewResult)
    api.save.mockImplementation(async (input) => {
      api.get.mockResolvedValue({ ...policy, revision: 2, last_request_id: input.body.request_id })
      return { revision: 2 }
    })
  })
  afterEach(() => {
    for (const client of clients.splice(0)) client.clear()
  })

  it('mounts local policy controls through the normal Studio access route', async () => {
    setup(<AppAccessConfigPage appId="app" />)
    expect(await screen.findByText('Leo')).toBeVisible()
    expect(api.get).toHaveBeenCalledOnce()
    expect(api.list).not.toHaveBeenCalled()
  })

  it('renders the read-only settings catalog without loading application details', async () => {
    setup(<PlusSettings catalog />)
    expect(await screen.findByText('permission.plus.publisher')).toBeVisible()
    expect(api.get).not.toHaveBeenCalled()
  })

  it('does not issue a manager query for a regular member', () => {
    setup(<PlusSettings />, 'normal')
    expect(api.list).not.toHaveBeenCalled()
    expect(api.get).not.toHaveBeenCalled()
  })

  it('keeps a draft when leaving preview, commits the reviewed revision and verifies readback', async () => {
    const user = userEvent.setup()
    setup(<PlusSettings />)
    await user.click(
      await screen.findByRole('combobox', { name: /permission.accessRule.exceptionPermissionFor/ }),
    )
    await user.click(await screen.findByRole('option', { name: 'permission.plus.publisher' }))
    await user.click(await previewButton())
    expect(await screen.findByText(/permission.plus.blocked/)).toBeVisible()
    expect(api.save).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: 'permission.discard.keepEditing' }))
    expect(await screen.findByText('permission.plus.publisher')).toBeInTheDocument()
    await user.click(await previewButton())
    await user.click(await saveButton())
    expect(await screen.findByText('common.api.saved')).toBeInTheDocument()
    expect(api.preview.mock.lastCall?.[0].body.scope_hash).toBe(policy.scope_hash)
    expect(api.save.mock.calls[0]?.[0].body).not.toHaveProperty('scope_hash')
    expect(api.save.mock.calls[0]?.[0].body).toMatchObject({
      base_revision: 1,
      preview_hash: previewResult.preview_hash,
      bindings: [{ account_id: 'leo', template: 'publisher' }],
      mode: 'selected',
      state: 'shadow',
    })
    expect(api.get.mock.calls.length).toBeGreaterThan(1)
  })

  it('blocks unsupported channels on active policies and allows going back to edit', async () => {
    api.get.mockResolvedValue({ ...policy, state: 'active' })
    api.preview.mockResolvedValue({ ...previewResult, blockers: ['api_key'] })
    const user = userEvent.setup()
    setup()
    expect(await screen.findByText('permission.plus.enable')).toBeInTheDocument()
    await user.click(await previewButton())
    expect(await saveButton()).toBeDisabled()
    expect(screen.getByRole('status')).toHaveTextContent('permission.plus.onSave')
    expect(screen.getByRole('status')).not.toHaveTextContent('permission.plus.active')
    expect(screen.getByRole('alert')).toHaveTextContent('app.endUser.apiKey')
    expect(api.save).not.toHaveBeenCalled()
  })

  it('forces reloading on conflict and never resubmits the stale preview', async () => {
    const user = userEvent.setup()
    api.save.mockRejectedValue(new ORPCError('CONFLICT', { status: 409 }))
    setup()
    await user.click(await previewButton())
    await user.click(await saveButton())
    expect(await screen.findByRole('alert')).toHaveTextContent('permission.plus.conflict')
    api.get.mockResolvedValue({ ...policy, revision: 2 })
    await user.click(
      screen.getByRole('button', { name: 'accountSettings.personalAccessToken.reload' }),
    )
    await user.click(await previewButton())
    await waitFor(() => expect(api.preview.mock.lastCall?.[0].body.base_revision).toBe(2))
    expect(api.save).toHaveBeenCalledOnce()
  })

  it.each([401, 403, 404])(
    'hides restricted content after a %s error during save',
    async (status) => {
      const user = userEvent.setup()
      setup()
      api.save.mockRejectedValue(new ORPCError('FORBIDDEN', { status }))
      await user.click(await previewButton())
      await user.click(await saveButton())
      expect(await screen.findByRole('alert')).toHaveTextContent('permission.loadFailed')
      expect(screen.queryByText('Leo')).not.toBeInTheDocument()
      expect(
        screen.queryByRole('button', { name: /common.operation.confirm/ }),
      ).not.toBeInTheDocument()
      expect(
        screen.queryByRole('button', { name: 'permission.discard.keepEditing' }),
      ).not.toBeInTheDocument()
    },
  )

  it('ignores a late response after the selected app changes', async () => {
    const first = createDeferred<ResourcePolicyDetailResponse>()
    api.get.mockReturnValueOnce(first.promise)
    const { rerender } = setup()
    await waitFor(() => expect(api.get).toHaveBeenCalledOnce())
    api.get.mockResolvedValue({
      ...policy,
      app_id: 'second',
      members: [{ ...reviewer, name: 'Uma' }],
    })
    rerender(<PlusAppAccessPage appId="second" />)
    expect(await screen.findByText('Uma')).toBeInTheDocument()
    await act(async () => {
      first.resolve(policy)
      await first.promise
    })
    expect(screen.queryByText('Leo')).not.toBeInTheDocument()
    expect(screen.getByText('Uma')).toBeInTheDocument()
  })

  it('distinguishes same-name accounts with a short suffix', async () => {
    api.get.mockResolvedValue({
      ...policy,
      members: [
        { ...reviewer, account_id: 'person-101234' },
        { ...reviewer, account_id: 'person-204567' },
      ],
    })
    setup()
    expect(await screen.findByRole('checkbox', { name: 'Leo · …101234' })).toBeVisible()
    expect(screen.getByRole('checkbox', { name: 'Leo · …204567' })).toBeVisible()
  })

  it('requires a fresh roster if the role or membership changed before preview', async () => {
    api.preview.mockRejectedValueOnce(new ORPCError('CONFLICT', { status: 409 }))
    const user = userEvent.setup()
    setup()
    await user.click(await previewButton())
    expect(await screen.findByRole('alert')).toHaveTextContent('permission.plus.conflict')
    const newHash = 'c'.repeat(64)
    api.get.mockResolvedValue({ ...policy, scope_hash: newHash })
    await user.click(
      screen.getByRole('button', { name: 'accountSettings.personalAccessToken.reload' }),
    )
    await user.click(await previewButton())
    await waitFor(() => expect(api.preview.mock.lastCall?.[0].body.scope_hash).toBe(newHash))
    expect(api.save).not.toHaveBeenCalled()
  })

  it('refuses a preview when the current member list has changed', async () => {
    api.preview.mockResolvedValue({ ...previewResult, changes: [] })
    const user = userEvent.setup()
    setup()
    await user.click(await previewButton())
    expect(await screen.findByRole('alert')).toHaveTextContent('permission.plus.conflict')
    expect(
      screen.queryByRole('button', { name: /common.operation.confirm/ }),
    ).not.toBeInTheDocument()
  })

  it('limits bulk selection to the current page and resets selection on search', async () => {
    const user = userEvent.setup()
    api.get.mockResolvedValue({
      ...policy,
      members: Array.from({ length: 11 }, (_, i) => ({
        ...reviewer,
        name: `Editor ${i}`,
        account_id: String(i),
      })),
    })
    setup()
    const selectAll = await screen.findByRole('checkbox', { name: 'common.operation.selectAll' })
    await user.click(selectAll)
    expect(
      screen.getByRole('combobox', { name: 'navigation.settings.permissionSet' }),
    ).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'common.pagination.next' }))
    expect(screen.getByText('Editor 10')).toBeVisible()
    expect(
      screen.queryByRole('combobox', { name: 'navigation.settings.permissionSet' }),
    ).not.toBeInTheDocument()
    await user.click(screen.getByRole('checkbox', { name: 'Editor 10' }))
    await user.type(screen.getByLabelText('common.operation.search'), 'Editor 3')
    expect(screen.getByText('Editor 3')).toBeVisible()
    expect(
      screen.queryByRole('combobox', { name: 'navigation.settings.permissionSet' }),
    ).not.toBeInTheDocument()
  })

  it('removes all prior bindings when explicitly returning to role inheritance', async () => {
    api.get.mockResolvedValue({
      ...policy,
      state: 'active',
      members: [{ ...reviewer, template: 'deny' }],
    })
    const user = userEvent.setup()
    setup()
    await user.click(
      await screen.findByRole('combobox', { name: 'permission.accessRule.allowedMembers' }),
    )
    await user.click(
      await screen.findByRole('option', { name: 'permission.accessRule.defaultPermission' }),
    )
    await user.click(await previewButton())
    await user.click(await saveButton())
    expect(api.save.mock.lastCall?.[0].body).toMatchObject({
      mode: 'inherit',
      state: 'active',
      bindings: [],
    })
  })

  it('refuses an unrelated workspace without trusting the prior app', async () => {
    const { rerender } = setup()
    expect(await screen.findByText('Leo')).toBeInTheDocument()
    api.get.mockResolvedValue({ ...policy, workspace_id: 'other', app_id: 'second' })
    rerender(<PlusAppAccessPage appId="second" />)
    expect(screen.queryByText('Leo')).not.toBeInTheDocument()
    expect(await screen.findByRole('alert')).toHaveTextContent('permission.loadFailed')
    expect(
      screen.queryByRole('button', { name: 'permission.level.preview' }),
    ).not.toBeInTheDocument()
  })

  it('does not report success if the write receipt does not match the readback', async () => {
    api.save.mockResolvedValue({ revision: 2 })
    const user = userEvent.setup()
    setup()
    await user.click(await previewButton())
    await user.click(await saveButton())
    expect(await screen.findByRole('alert')).toHaveTextContent('permission.plus.conflict')
    expect(screen.queryByText('common.api.saved')).not.toBeInTheDocument()
  })

  it('requires a new preview to restore a previous version from a freeze', async () => {
    api.get.mockResolvedValue({
      ...policy,
      revision: 3,
      state: 'frozen',
      history: [
        {
          actor_id: 'manager',
          created_at: '2026-01-01T00:00:00Z',
          mode: 'all',
          state: 'active',
          revision: 2,
        },
        {
          actor_id: 'manager',
          created_at: '2026-01-01T00:00:00Z',
          mode: 'all',
          state: 'shadow',
          revision: 1,
        },
      ],
    })
    api.restore.mockImplementation(async (input) => {
      api.get.mockResolvedValue({
        ...policy,
        revision: 4,
        last_request_id: input.body.request_id,
        state: 'active',
      })
      return { revision: 4 }
    })
    const user = userEvent.setup()
    setup()
    await user.click(await screen.findByText('permission.plus.restore'))
    const previews = screen.getAllByRole('button', { name: 'permission.level.preview' })
    expect(previews).toHaveLength(2)
    await user.click(previews[1]!)
    await user.click(await saveButton())
    expect(api.preview.mock.lastCall?.[0].body).toMatchObject({
      target_revision: 2,
      scope_hash: policy.scope_hash,
      bindings: [],
      mode: 'all',
      state: 'active',
    })
    expect(api.restore.mock.lastCall?.[0].body).toMatchObject({
      base_revision: 3,
      target_revision: 2,
      reason: 'rollback',
      preview_hash: previewResult.preview_hash,
    })
    expect(await screen.findByText('common.api.saved')).toBeInTheDocument()
  })
})
