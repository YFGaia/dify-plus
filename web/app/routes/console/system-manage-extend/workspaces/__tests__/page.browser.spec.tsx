import type { ManagedWorkspace } from '../page'
import { render } from 'vitest-browser-react'
import { createConsoleQueryWrapper } from '@/test/console/query-data'
import { QueryClientTestProvider } from '@/test/console/query-provider'
import { setupFakeApi } from '@/test/fake-api'
import WorkspacesPage from '../page'

const workspaceId = '11111111-1111-4111-8111-111111111111'
const accountId = '22222222-2222-4222-8222-222222222222'
const initial: ManagedWorkspace = {
  id: workspaceId,
  name: 'Headquarters',
  created_at: 1740000000,
  owner: { id: accountId, name: 'Manager', email: 'manager@example.com' },
  is_exited: false,
  is_initial: true,
  status: 'normal',
  member_count: 5,
  allow_member_invite: true,
  allow_owner_transfer: true,
}
const branch: ManagedWorkspace = {
  ...initial,
  id: '33333333-3333-4333-8333-333333333333',
  name: 'London',
  is_initial: false,
}
const summary = {
  id: workspaceId,
  name: initial.name,
  role: 'admin',
  plan: null,
  credits: null,
  admin_extend: false,
  tenant_extend: false,
} as const
const api = setupFakeApi(() => ({
  console: {
    workspaces: { current: { summary: { get: () => summary } } },
    systemManageExtend: {
      permissions: {
        get: () => ({ account_id: accountId, workspace_id: workspaceId, can_manage_system: true }),
      },
      workspaces: {
        get: ({ query } = {}) => {
          const page = query?.page ?? 1
          const data = query?.keyword ? [] : [page === 1 ? initial : branch]
          return {
            data,
            page,
            total: query?.keyword ? 0 : 21,
            limit: 20,
            has_more: page === 1 && !query?.keyword,
          }
        },
        post: () => ({ workspace_id: branch.id }),
        byWorkspaceId: {
          impact: { get: () => ({ app_count: 7, scheduled_trigger_count: 3, api_key_count: 9 }) },
          patch: () => ({ result: 'success' }),
          members: {
            get: ({ query }) => ({
              data: [
                {
                  id: accountId,
                  name: 'Alex',
                  email: 'alex@example.com',
                  role: 'editor',
                  status: 'active',
                },
              ],
              total: 1,
              page: 1,
              limit: query?.limit ?? 10,
              has_more: false,
              assignable_roles: ['normal', 'editor', 'admin'],
            }),
            post: () => ({ result: 'success' }),
          },
        },
      },
    },
  },
}))

function renderDirectory(edition: 'COMMUNITY' | 'ENTERPRISE' = 'COMMUNITY', rbac = false) {
  const { queryClient } = createConsoleQueryWrapper({
    systemFeatures: { deployment_edition: edition, rbac_enabled: rbac },
    accountProfile: { id: accountId },
    currentWorkspace: summary,
  })
  return render(
    <QueryClientTestProvider queryClient={queryClient}>
      <WorkspacesPage />
    </QueryClientTestProvider>,
  )
}

it('limits the management directory to Community even on a direct visit', async () => {
  const screen = await renderDirectory('ENTERPRISE')
  await expect
    .element(screen.getByRole('alert'))
    .toHaveTextContent('extend.systemManage.common.noPermission')
  expect(api.console.systemManageExtend.workspaces.get).not.toHaveBeenCalled()
})

it('resets paging for a search, then restores the initial workspace and its protected action', async () => {
  const screen = await renderDirectory()
  await expect.element(screen.getByText('manager@example.com')).toBeVisible()
  await screen.getByRole('button', { name: 'common.pagination.next' }).click()
  await expect.element(screen.getByText('London')).toBeVisible()
  await screen.getByRole('searchbox').fill(' missing ')
  await screen.getByRole('button', { name: 'common.operation.search' }).click()
  await expect.element(screen.getByText('navigation.mainNav.workspace.noResults')).toBeVisible()
  expect(api.console.systemManageExtend.workspaces.get).toHaveBeenLastCalledWith(
    expect.objectContaining({ query: { keyword: 'missing', page: 1, limit: 20 } }),
  )
  await screen.getByRole('button', { name: 'common.operation.reset' }).click()
  await expect.element(screen.getByText('extend.systemManage.workspaces.initial')).toBeVisible()
  await screen.getByRole('button', { name: /moreActionsFor/ }).click()
  await expect
    .element(screen.getByRole('menuitem', { name: 'extend.systemManage.workspaces.add' }))
    .toHaveAttribute('aria-disabled', 'true')
})

it('disables adding members to another workspace under RBAC', async () => {
  const screen = await renderDirectory('COMMUNITY', true)
  await screen.getByRole('button', { name: 'common.pagination.next' }).click()
  await expect.element(screen.getByText('London')).toBeVisible()
  await screen.getByRole('button', { name: /moreActionsFor/ }).click()
  await expect
    .element(screen.getByRole('menuitem', { name: 'extend.systemManage.workspaces.add' }))
    .toHaveAttribute('aria-disabled', 'true')
})

it('refreshes the directory after creating a workspace with another owner', async () => {
  const screen = await renderDirectory()
  await expect.element(screen.getByText('manager@example.com')).toBeVisible()
  await screen.getByRole('button', { name: 'common.workspace.create.title' }).click()
  const dialog = screen.getByRole('dialog')
  await dialog.getByRole('textbox', { name: 'common.workspace.create.name' }).fill(branch.name)
  await dialog
    .getByRole('textbox', { name: 'common.workspace.create.ownerEmail' })
    .fill('owner@example.com')
  api.console.systemManageExtend.workspaces.get.mockReturnValueOnce({
    data: [branch, initial],
    page: 1,
    total: 2,
    limit: 20,
    has_more: false,
  })
  await dialog.getByRole('button', { name: 'common.operation.create' }).click()
  await expect.element(screen.getByText(branch.name)).toBeVisible()
  expect(api.console.systemManageExtend.workspaces.post).toHaveBeenCalledWith(
    expect.objectContaining({
      body: expect.objectContaining({ name: branch.name, owner_email: 'owner@example.com' }),
    }),
  )
})

async function openBranchAction(label: string) {
  const screen = await renderDirectory()
  await screen.getByRole('button', { name: 'common.pagination.next' }).click()
  await expect.element(screen.getByText('London')).toBeVisible()
  await screen.getByRole('button', { name: /moreActionsFor/ }).click()
  await screen.getByRole('menuitem', { name: label }).click()
  return screen
}

it('renames the selected workspace without changing the active one', async () => {
  const screen = await openBranchAction('common.operation.edit')
  const dialog = screen.getByRole('dialog')
  await dialog.getByRole('textbox').fill('  Europe  ')
  await dialog.getByRole('button', { name: 'common.operation.save' }).click()
  await expect.element(dialog).not.toBeInTheDocument()
  expect(api.console.systemManageExtend.workspaces.byWorkspaceId.patch).toHaveBeenCalledWith(
    expect.objectContaining({ params: { workspace_id: branch.id }, body: { name: 'Europe' } }),
  )
})

it('reads the selected workspace roster and displays the member role', async () => {
  const screen = await openBranchAction('extend.systemManage.workspaces.members')
  const dialog = screen.getByRole('dialog')
  await expect.element(dialog.getByText('alex@example.com')).toBeVisible()
  await expect
    .element(dialog.getByText('accountSettings.personalAccessToken.roleEditor'))
    .toBeVisible()
  expect(api.console.systemManageExtend.workspaces.byWorkspaceId.members.get).toHaveBeenCalledWith(
    expect.objectContaining({ params: { workspace_id: branch.id }, query: { page: 1, limit: 10 } }),
  )
})

it('offers only assignable roles and adds an account to the selected workspace', async () => {
  const screen = await openBranchAction('extend.systemManage.workspaces.add')
  const dialog = screen.getByRole('dialog')
  await dialog.getByRole('textbox').fill('new@example.com')
  await dialog.getByRole('combobox').click()
  await expect.element(screen.getByRole('option', { name: /roleEditor/ })).toBeVisible()
  await expect
    .element(screen.getByRole('option', { name: /roleOwner|roleDatasetOperator/ }))
    .not.toBeInTheDocument()
  await screen.getByRole('option', { name: /roleEditor/ }).click()
  await dialog.getByRole('button', { name: 'common.operation.save' }).click()
  await expect.element(dialog).not.toBeInTheDocument()
  expect(api.console.systemManageExtend.workspaces.byWorkspaceId.members.post).toHaveBeenCalledWith(
    expect.objectContaining({
      params: { workspace_id: branch.id },
      body: { email: 'new@example.com', role: 'editor' },
    }),
  )
})

it('protects the initialization workspace from status changes', async () => {
  const screen = await renderDirectory()
  await screen.getByRole('button', { name: /moreActionsFor/ }).click()
  await screen.getByRole('menuitem', { name: 'common.operation.edit' }).click()
  const dialog = screen.getByRole('dialog')
  await expect.element(dialog.getByRole('textbox')).toBeVisible()
  await expect.element(dialog.getByRole('combobox')).not.toBeInTheDocument()
})

it('requires confirmation and sends only the state transition for an unchanged name', async () => {
  const screen = await openBranchAction('common.operation.edit')
  const dialog = screen.getByRole('dialog')
  await dialog.getByRole('combobox').click()
  await screen.getByRole('option', { name: 'extend.systemManage.workspaces.archived' }).click()
  const save = dialog.getByRole('button', { name: 'common.operation.save' })
  await expect.element(dialog.getByText(/schedules · 3/)).toBeVisible()
  await expect.element(save).toBeDisabled()
  await dialog.getByRole('checkbox', { name: /confirmStatus/ }).click()
  await save.click()
  await expect.element(dialog).not.toBeInTheDocument()
  expect(api.console.systemManageExtend.workspaces.byWorkspaceId.patch).toHaveBeenCalledWith(
    expect.objectContaining({
      params: { workspace_id: branch.id },
      body: { status: 'archive', expected_status: 'normal' },
    }),
  )
})

it('changes only the invitation policy while retaining the ownership transfer setting', async () => {
  const screen = await openBranchAction('common.operation.edit')
  const dialog = screen.getByRole('dialog')
  await dialog.getByRole('checkbox', { name: /allowMemberInvite/ }).click()
  await expect
    .element(dialog.getByText('extend.systemManage.workspaces.dialog.policyHint'))
    .toBeVisible()
  await dialog.getByRole('button', { name: 'common.operation.save' }).click()
  await expect.element(dialog).not.toBeInTheDocument()
  expect(api.console.systemManageExtend.workspaces.byWorkspaceId.patch).toHaveBeenCalledWith(
    expect.objectContaining({
      params: { workspace_id: branch.id },
      body: { allow_member_invite: false, allow_owner_transfer: true },
    }),
  )
})
