import type { ManagedWorkspace } from '../page'
import { render } from 'vitest-browser-react'
import { createConsoleQueryWrapper } from '@/test/console/query-data'
import { QueryClientTestProvider } from '@/test/console/query-provider'
import { apiError, setupFakeApi } from '@/test/fake-api'
import WorkspacesPage from '../page'

const scopeId = '11111111-1111-4111-8111-111111111111'
const accountId = '22222222-2222-4222-8222-222222222222'
const workspace: ManagedWorkspace = {
  id: '33333333-3333-4333-8333-333333333333',
  name: 'Operations',
  created_at: 1740000000,
  owner: null,
  is_initial: false,
  is_exited: false,
  status: 'normal',
  member_count: 3,
  allow_member_invite: true,
  allow_owner_transfer: true,
}
const inventory = {
  workspace_id: workspace.id,
  can_edit: true,
  install_permission: 'admins',
  plugin_allowlist: null,
  file_count: 39,
  file_bytes: 2048,
  provider_credentials: 11,
  model_credentials: 14,
  tool_credentials: 8,
} as const
const api = setupFakeApi(() => ({
  console: {
    systemManageExtend: {
      permissions: {
        get: () => ({ account_id: accountId, workspace_id: scopeId, can_manage_system: true }),
      },
      workspaces: {
        get: () => ({ data: [workspace], page: 1, limit: 20, total: 1, has_more: false }),
        byWorkspaceId: {
          resources: {
            get: () => inventory,
            put: () => ({ result: 'success' }),
          },
        },
      },
    },
  },
}))

async function openResources(rbac = false) {
  const { queryClient } = createConsoleQueryWrapper({
    systemFeatures: { deployment_edition: 'COMMUNITY', rbac_enabled: rbac },
    accountProfile: { id: accountId },
    currentWorkspace: { id: scopeId, role: 'admin' },
  })
  const screen = await render(
    <QueryClientTestProvider queryClient={queryClient}>
      <WorkspacesPage />
    </QueryClientTestProvider>,
  )
  await screen.getByRole('button', { name: /moreActionsFor/ }).click()
  await screen
    .getByRole('menuitem', { name: 'extend.systemManage.workspaces.resources.title' })
    .click()
  const dialog = screen.getByRole('dialog')
  await expect.element(dialog.getByRole('radio', { name: 'plugin.privilege.admins' })).toBeChecked()
  return dialog
}

it('shows exact file and credential counts and changes only installation access on the selected workspace', async () => {
  const dialog = await openResources()
  for (const metric of ['39', '2048 (2.00 KB)', '11', '14', '8'])
    await expect.element(dialog.getByText(metric)).toBeVisible()
  const save = dialog.getByRole('button', { name: 'common.operation.save' })
  await expect.element(save).toBeDisabled()
  await dialog.getByRole('radio', { name: 'plugin.privilege.noone' }).click()
  await save.click()
  await expect.element(dialog).not.toBeInTheDocument()
  expect(
    api.console.systemManageExtend.workspaces.byWorkspaceId.resources.put,
  ).toHaveBeenCalledExactlyOnceWith(
    expect.objectContaining({
      params: { workspace_id: workspace.id },
      body: { expected_install_permission: 'admins', install_permission: 'noone' },
    }),
  )
})

it.each([
  { draft: '', expected: [] },
  { draft: ' Team/lookup \nAcme/rss', expected: ['Acme/rss', 'Team/lookup'] },
])(
  'keeps an enabled empty allowlist distinct from a disabled list and preserves exact identifiers ($draft)',
  async ({ draft, expected }) => {
    const dialog = await openResources()
    await dialog.getByRole('checkbox').click()
    const field = dialog.getByRole('textbox')
    const save = dialog.getByRole('button', { name: 'common.operation.save' })
    await field.fill('team/a\nteam/a')
    await save.click()
    await expect
      .element(dialog.getByText('extend.systemManage.workspaces.resources.invalidList'))
      .toBeVisible()
    await field.fill(draft)
    await save.click()
    await expect.element(dialog).not.toBeInTheDocument()
    expect(
      api.console.systemManageExtend.workspaces.byWorkspaceId.resources.put,
    ).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({
        body: {
          install_permission: 'admins',
          expected_install_permission: 'admins',
          plugin_allowlist: expected,
          expected_plugin_allowlist: null,
        },
      }),
    )
  },
)

it('removes the restriction without silently ignoring the original allowlist', async () => {
  api.console.systemManageExtend.workspaces.byWorkspaceId.resources.get.mockReturnValueOnce({
    ...inventory,
    plugin_allowlist: ['acme/search'],
  })
  const dialog = await openResources()
  await expect.element(dialog.getByRole('textbox')).toHaveValue('acme/search')
  await dialog.getByRole('checkbox').click()
  await dialog.getByRole('button', { name: 'common.operation.save' }).click()
  await expect.element(dialog).not.toBeInTheDocument()
  expect(
    api.console.systemManageExtend.workspaces.byWorkspaceId.resources.put,
  ).toHaveBeenCalledExactlyOnceWith(
    expect.objectContaining({
      body: {
        install_permission: 'admins',
        expected_install_permission: 'admins',
        plugin_allowlist: null,
        expected_plugin_allowlist: ['acme/search'],
      },
    }),
  )
})

it.each([
  ['rbac', 'extend.systemManage.workspaces.resources.rbac'],
  ['archive', 'extend.systemManage.workspaces.archived'],
  ['denied', 'extend.systemManage.common.noPermission'],
])('keeps resources read-only for %s', async (mode, reason) => {
  if (mode === 'archive')
    api.console.systemManageExtend.workspaces.get.mockReturnValueOnce({
      data: [{ ...workspace, status: 'archive' }],
      page: 1,
      limit: 20,
      total: 1,
      has_more: false,
    })
  if (mode === 'denied')
    api.console.systemManageExtend.workspaces.byWorkspaceId.resources.get.mockReturnValueOnce({
      ...inventory,
      can_edit: false,
    })
  const dialog = await openResources(mode === 'rbac')
  await expect.element(dialog.getByText(reason)).toBeVisible()
  await expect.element(dialog.getByRole('checkbox')).toHaveAttribute('aria-disabled', 'true')
  await expect
    .element(dialog.getByRole('radio', { name: 'plugin.privilege.everyone' }))
    .toHaveAttribute('aria-disabled', 'true')
  await expect
    .element(dialog.getByRole('button', { name: 'common.operation.save' }))
    .not.toBeInTheDocument()
})

it('blocks a stale permission write when a local administrator changed it', async () => {
  api.console.systemManageExtend.workspaces.byWorkspaceId.resources.put.mockImplementationOnce(
    () => {
      throw apiError({ status: 409, code: 'workspace_plugin_policy_conflict', message: 'Conflict' })
    },
  )
  const dialog = await openResources()
  await dialog.getByRole('radio', { name: 'plugin.privilege.everyone' }).click()
  const save = dialog.getByRole('button', { name: 'common.operation.save' })
  await save.click()
  await expect
    .element(dialog.getByRole('alert'))
    .toHaveTextContent('extend.systemManage.workspaces.dialog.conflict')
  await expect.element(save).toBeDisabled()
})
