import type { ManagedWorkspace } from '../page'
import { render } from 'vitest-browser-react'
import { createConsoleQueryWrapper } from '@/test/console/query-data'
import { QueryClientTestProvider } from '@/test/console/query-provider'
import { setupFakeApi } from '@/test/fake-api'
import WorkspacesPage from '../page'

const scopeId = '11111111-1111-4111-8111-111111111111'
const accountId = '22222222-2222-4222-8222-222222222222'
const owner = {
  id: '33333333-3333-4333-8333-333333333333',
  name: 'Former',
  email: 'old@example.com',
}
const branch: ManagedWorkspace = {
  id: '44444444-4444-4444-8444-444444444444',
  name: 'London',
  created_at: 1740000000,
  owner,
  is_exited: false,
  is_initial: false,
  status: 'normal',
  member_count: 12,
  allow_member_invite: true,
  allow_owner_transfer: true,
}
const member = {
  id: '55555555-5555-4555-8555-555555555555',
  name: 'Alex',
  email: 'alex@example.com',
  status: 'active',
  role: 'editor',
}
const api = setupFakeApi(() => ({
  console: {
    systemManageExtend: {
      permissions: {
        get: () => ({ account_id: accountId, workspace_id: scopeId, can_manage_system: true }),
      },
      workspaces: {
        get: () => ({ data: [branch], page: 1, limit: 20, total: 1, has_more: false }),
        byWorkspaceId: {
          members: {
            get: ({ query }) => {
              const page = query?.page ?? 1
              return {
                data:
                  page === 1
                    ? [
                        { ...owner, status: 'active', role: 'owner' },
                        { ...member, id: accountId },
                        {
                          ...member,
                          id: '77777777-7777-4777-8777-777777777777',
                          status: 'pending',
                        },
                      ]
                    : [
                        member,
                        {
                          ...member,
                          id: '66666666-6666-4666-8666-666666666666',
                          name: 'Taylor',
                          email: 'taylor@example.com',
                        },
                      ],
                page,
                limit: 10,
                total: 12,
                has_more: page === 1,
                assignable_roles: [],
              }
            },
          },
          transferOwner: { post: () => ({ result: 'success' }) },
        },
      },
    },
  },
}))

async function renderDirectory(rbac = false) {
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
  return screen
}

it('requires confirmation for the selected eligible member and sends the original owner as a precondition', async () => {
  const screen = await renderDirectory()
  await screen
    .getByRole('menuitem', { name: 'extend.systemManage.workspaces.transferOwner' })
    .click()
  const dialog = screen.getByRole('dialog')
  await expect
    .element(dialog.getByText('extend.systemManage.workspaces.transferEmpty'))
    .toBeVisible()
  await expect.element(dialog.getByRole('radio')).not.toBeInTheDocument()
  await dialog.getByRole('button', { name: 'common.pagination.next' }).click()
  await dialog.getByRole('radio', { name: /Taylor/ }).click()
  await dialog.getByRole('checkbox').click()
  await dialog.getByRole('radio', { name: /Alex/ }).click()
  await expect.element(dialog.getByRole('checkbox')).not.toBeChecked()
  const confirm = dialog.getByRole('button', {
    name: 'extend.systemManage.workspaces.transferOwner',
  })
  await expect.element(confirm).toBeDisabled()
  await dialog.getByRole('checkbox').click()
  await confirm.click()
  await expect.element(dialog).not.toBeInTheDocument()
  expect(
    api.console.systemManageExtend.workspaces.byWorkspaceId.transferOwner.post,
  ).toHaveBeenCalledExactlyOnceWith(
    expect.objectContaining({
      params: { workspace_id: branch.id },
      body: { expected_owner_id: owner.id, new_owner_id: member.id },
    }),
  )
})

it('does not allow platform ownership transfer in RBAC mode', async () => {
  const screen = await renderDirectory(true)
  await expect
    .element(screen.getByRole('menuitem', { name: 'extend.systemManage.workspaces.transferOwner' }))
    .toHaveAttribute('aria-disabled', 'true')
})
