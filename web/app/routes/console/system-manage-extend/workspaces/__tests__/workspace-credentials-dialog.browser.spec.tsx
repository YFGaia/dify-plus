import type { ManagedWorkspace } from '../page'
import { render } from 'vitest-browser-react'
import { createConsoleQueryWrapper } from '@/test/console/query-data'
import { QueryClientTestProvider } from '@/test/console/query-provider'
import { apiError, setupFakeApi } from '@/test/fake-api'
import WorkspacesPage from '../page'

const sourceId = '11111111-1111-4111-8111-111111111111'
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
const modelId = '44444444-4444-4444-8444-444444444444'
const grantId = '55555555-5555-4555-8555-555555555555'
const directory = {
  workspace_id: workspace.id,
  source_workspace_id: sourceId,
  can_grant: true,
  credentials: [
    {
      kind: 'model' as const,
      credential_id: modelId,
      provider: 'example',
      model: 'shared-llm',
      name: 'Studio',
      available: true,
      grant_id: null,
    },
    {
      kind: 'provider' as const,
      credential_id: '66666666-6666-4666-8666-666666666666',
      provider: 'occupied',
      model: null,
      name: 'Unavailable',
      available: false,
      grant_id: null,
    },
    {
      kind: 'tool' as const,
      credential_id: '77777777-7777-4777-8777-777777777777',
      provider: '',
      model: null,
      name: '',
      available: false,
      grant_id: grantId,
    },
  ],
}
const api = setupFakeApi(() => ({
  console: {
    systemManageExtend: {
      permissions: {
        get: () => ({ account_id: accountId, workspace_id: sourceId, can_manage_system: true }),
      },
      workspaces: {
        get: () => ({ data: [workspace], total: 1, limit: 20, page: 1, has_more: false }),
        byWorkspaceId: {
          credentialGrants: {
            get: () => directory,
            post: () => ({ result: 'success' }),
            byGrantId: { delete: () => ({ result: 'success' }) },
          },
        },
      },
    },
  },
}))

const label = 'extend.systemManage.workspaces.credentials.title'
async function openMenu() {
  const { queryClient } = createConsoleQueryWrapper({
    systemFeatures: { deployment_edition: 'COMMUNITY' },
    accountProfile: { id: accountId },
    currentWorkspace: { id: sourceId, role: 'admin' },
  })
  const screen = await render(
    <QueryClientTestProvider queryClient={queryClient}>
      <WorkspacesPage />
    </QueryClientTestProvider>,
  )
  await screen.getByRole('button', { name: /moreActionsFor/ }).click()
  return screen
}

it('grants only the selected model reference to the target workspace', async () => {
  const screen = await openMenu()
  await screen.getByRole('menuitem', { name: label }).click()
  const dialog = screen.getByRole('dialog')
  await expect
    .element(dialog.getByRole('radio', { name: /Unavailable/ }))
    .toHaveAttribute('aria-disabled', 'true')
  const submit = dialog.getByRole('button', { name: 'tools.mcp.authorize' })
  await expect.element(submit).toBeDisabled()
  await dialog.getByRole('radio', { name: /Studio/ }).click()
  await submit.click()
  await expect.element(dialog).not.toBeInTheDocument()
  expect(
    api.console.systemManageExtend.workspaces.byWorkspaceId.credentialGrants.post,
  ).toHaveBeenCalledExactlyOnceWith(
    expect.objectContaining({
      params: { workspace_id: workspace.id },
      body: { kind: 'model', credential_id: modelId },
    }),
  )
})

it('allows revoking a deleted source by grant ID even when the target is archived', async () => {
  const { workspaces } = api.console.systemManageExtend
  workspaces.get.mockReturnValueOnce({
    data: [{ ...workspace, status: 'archive' }],
    total: 1,
    limit: 20,
    page: 1,
    has_more: false,
  })
  workspaces.byWorkspaceId.credentialGrants.get.mockReturnValueOnce({
    ...directory,
    can_grant: false,
  })
  const screen = await openMenu()
  await screen.getByRole('menuitem', { name: label }).click()
  const dialog = screen.getByRole('dialog')
  await expect
    .element(dialog.getByRole('radio', { name: /Studio/ }))
    .toHaveAttribute('aria-disabled', 'true')
  await dialog.getByText(grantId).click()
  await dialog
    .getByRole('button', { name: 'extend.systemManage.workspaces.credentials.revoke' })
    .click()
  await expect.element(dialog).not.toBeInTheDocument()
  expect(
    workspaces.byWorkspaceId.credentialGrants.byGrantId.delete,
  ).toHaveBeenCalledExactlyOnceWith(
    expect.objectContaining({ params: { workspace_id: workspace.id, grant_id: grantId } }),
  )
})

it('does not offer a grant to the source workspace itself', async () => {
  api.console.systemManageExtend.workspaces.get.mockReturnValueOnce({
    data: [{ ...workspace, id: sourceId, is_initial: true }],
    page: 1,
    total: 1,
    limit: 20,
    has_more: false,
  })
  const screen = await openMenu()
  await expect.element(screen.getByRole('menuitem', { name: label })).not.toBeInTheDocument()
})

it('never renders credentials returned for a different target', async () => {
  api.console.systemManageExtend.workspaces.byWorkspaceId.credentialGrants.get.mockReturnValueOnce({
    ...directory,
    workspace_id: sourceId,
  })
  const screen = await openMenu()
  await screen.getByRole('menuitem', { name: label }).click()
  const dialog = screen.getByRole('dialog')
  await expect.element(dialog.getByRole('alert')).toBeVisible()
  await expect.element(dialog.getByRole('radio')).not.toBeInTheDocument()
})

it('stops stale edits after a competing credential grant', async () => {
  api.console.systemManageExtend.workspaces.byWorkspaceId.credentialGrants.post.mockImplementationOnce(
    () => {
      throw apiError({ status: 409, code: 'workspace_credential_conflict', message: 'Conflict' })
    },
  )
  const screen = await openMenu()
  await screen.getByRole('menuitem', { name: label }).click()
  const dialog = screen.getByRole('dialog')
  await dialog.getByRole('radio', { name: /Studio/ }).click()
  const submit = dialog.getByRole('button', { name: 'tools.mcp.authorize' })
  await submit.click()
  await expect
    .element(dialog.getByRole('alert'))
    .toHaveTextContent('extend.systemManage.workspaces.dialog.conflict')
  await expect.element(submit).toBeDisabled()
})
