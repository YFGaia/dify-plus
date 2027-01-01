import type { ManagedWorkspaceExitReviewResponse } from '@dify/contracts/api/console/system-manage-extend/types.gen'
import type { ManagedWorkspace } from '../page'
import { page as browserPage } from 'vite-plus/test/browser'
import { render } from 'vitest-browser-react'
import { createConsoleQueryWrapper } from '@/test/console/query-data'
import { QueryClientTestProvider } from '@/test/console/query-provider'
import { apiError, setupFakeApi } from '@/test/fake-api'
import WorkspacesPage from '../page'

const workspaceId = '11111111-1111-4111-8111-111111111111'
const accountId = '22222222-2222-4222-8222-222222222222'
const branch: ManagedWorkspace = {
  id: '33333333-3333-4333-8333-333333333333',
  name: 'London',
  created_at: 1740000000,
  owner: null,
  is_exited: false,
  is_initial: false,
  status: 'archive',
  member_count: 2,
  allow_member_invite: true,
  allow_owner_transfer: true,
}
const review: ManagedWorkspaceExitReviewResponse = {
  workspace_id: branch.id,
  status: 'archive',
  is_initial: false,
  member_count: 2,
  app_count: 3,
  agent_count: 4,
  dataset_count: 5,
  api_key_count: 6,
  scheduled_trigger_count: 7,
  unfinished_workflow_count: 0,
  knowledge_fs_count: 8,
  blockers: [],
  manual_checks: [
    'backups',
    'running_tasks',
    'credentials',
    'shared_resources',
    'identity_bindings',
    'storage',
    'billing',
  ],
  recovery_checks: ['owner_access', 'credentials', 'scheduled_tasks', 'resources', 'billing'],
  review_version: 'a'.repeat(64),
  exit_record: null,
}
const api = setupFakeApi(() => ({
  console: {
    systemManageExtend: {
      permissions: {
        get: () => ({ account_id: accountId, workspace_id: workspaceId, can_manage_system: true }),
      },
      workspaces: {
        get: () => ({ data: [branch], total: 1, page: 1, limit: 20, has_more: false }),
        byWorkspaceId: {
          exitReview: { get: () => review },
          exit: { post: () => ({ result: 'success' }) },
          recover: { post: () => ({ result: 'success' }) },
          auditLogs: {
            get: ({ query }) => {
              const page = query?.page ?? 1
              return {
                data: [
                  {
                    id: 'event1',
                    action: query?.action ?? 'managed_workspace.archive',
                    operator_id: accountId,
                    operator_name: page === 1 ? 'London manager' : null,
                    created_at: 1740000000,
                  },
                ],
                total: 21,
                page,
                limit: 20,
                has_more: page === 1,
              }
            },
          },
        },
      },
    },
  },
}))
async function openMenu() {
  const { queryClient } = createConsoleQueryWrapper({
    accountProfile: { id: accountId },
    currentWorkspace: { id: workspaceId, role: 'admin' },
  })
  const screen = await render(
    <QueryClientTestProvider queryClient={queryClient}>
      <WorkspacesPage />
    </QueryClientTestProvider>,
  )
  await screen.getByRole('button', { name: /moreActionsFor/ }).click()
  return screen
}

async function openReview(action: 'exit' | 'audit') {
  const screen = await openMenu()
  await screen
    .getByRole('menuitem', { name: `extend.systemManage.workspaces.${action}.title` })
    .click()
  return screen.getByRole('dialog')
}

it('retains manual checks for an archived workspace without automatic blockers', async () => {
  const dialog = await openReview('exit')
  await expect
    .element(dialog.getByText('extend.systemManage.workspaces.exit.backups'))
    .toBeVisible()
  await expect.element(dialog.getByText('permission.group.billing')).toBeVisible()
  await expect
    .element(dialog.getByRole('heading', { name: /exit.blockers/ }))
    .toHaveTextContent('extend.systemManage.workspaces.exit.blockers · 0')
  await expect.element(dialog.getByRole('button', { name: /delete/i })).not.toBeInTheDocument()
  expect(
    api.console.systemManageExtend.workspaces.byWorkspaceId.exitReview.get,
  ).toHaveBeenCalledWith(expect.objectContaining({ params: { workspace_id: branch.id } }))
})

it('blocks exit for unfinished workflows and shows resources without deleting them', async () => {
  api.console.systemManageExtend.workspaces.byWorkspaceId.exitReview.get.mockReturnValueOnce({
    ...review,
    blockers: ['unfinished_workflows'],
    unfinished_workflow_count: 3,
  })
  const dialog = await openReview('exit')
  await expect
    .element(dialog.getByRole('heading', { name: /exit.blockers/ }))
    .toHaveTextContent('extend.systemManage.workspaces.exit.blockers · 1')
  await expect.element(dialog.getByText('KnowledgeFS')).toBeVisible()
  await expect
    .element(dialog.getByRole('button', { name: 'extend.systemManage.workspaces.exit.submit' }))
    .not.toBeInTheDocument()
})

it('requires every check and the exact workspace ID before submitting the reviewed exit', async () => {
  const dialog = await openReview('exit')
  const submit = dialog.getByRole('button', { name: 'extend.systemManage.workspaces.exit.submit' })
  await dialog.getByRole('textbox').fill(workspaceId)
  const items = dialog.getByRole('checkbox')
  await expect.element(items.first()).toBeVisible()
  for (const item of items.all()) await item.click()
  await expect.element(submit).toBeDisabled()
  await dialog.getByRole('textbox').fill(branch.id)
  await items.first().click()
  await expect.element(submit).toBeDisabled()
  await items.first().click()
  await submit.click()
  await expect.element(dialog).not.toBeInTheDocument()
  expect(
    api.console.systemManageExtend.workspaces.byWorkspaceId.exit.post,
  ).toHaveBeenCalledExactlyOnceWith(
    expect.objectContaining({
      params: { workspace_id: branch.id },
      body: {
        confirm_workspace_id: branch.id,
        review_version: review.review_version,
        checks: review.manual_checks,
      },
    }),
  )
})

it('clears every confirmation after a stale review is refreshed', async () => {
  const dialog = await openReview('exit')
  const detail = api.console.systemManageExtend.workspaces.byWorkspaceId
  detail.exit.post.mockImplementationOnce(() => {
    throw apiError({ status: 409, code: 'managed_workspace_status_conflict', message: 'Conflict' })
  })
  await dialog.getByRole('textbox').fill(branch.id)
  for (const item of dialog.getByRole('checkbox').all()) await item.click()
  const submit = dialog.getByRole('button', { name: 'extend.systemManage.workspaces.exit.submit' })
  await submit.click()
  await expect.element(dialog.getByRole('alert')).toBeVisible()
  await expect.element(submit).toBeDisabled()
  detail.exitReview.get.mockReturnValueOnce({ ...review, review_version: 'b'.repeat(64) })
  await dialog.getByRole('button', { name: 'common.operation.retry' }).click()
  await expect.element(dialog.getByRole('textbox')).toHaveValue('')
  await expect.element(dialog.getByRole('checkbox').first()).not.toBeChecked()
})

it('compares the offboarding snapshot and requires separate recovery checks', async () => {
  api.console.systemManageExtend.workspaces.get.mockReturnValueOnce({
    data: [{ ...branch, is_exited: true }],
    total: 1,
    page: 1,
    limit: 20,
    has_more: false,
  })
  api.console.systemManageExtend.workspaces.byWorkspaceId.exitReview.get.mockReturnValueOnce({
    ...review,
    exit_record: {
      exited_at: '2026-12-31T12:00:00Z',
      restored_at: null,
      revoked_grant_count: 4,
      manual_checks: review.manual_checks,
      recovery_checks: [],
      baseline: {
        member_count: 2,
        app_count: 17,
        agent_count: 4,
        dataset_count: 5,
        api_key_count: 6,
        scheduled_trigger_count: 7,
        unfinished_workflow_count: 0,
        knowledge_fs_count: 8,
      },
    },
  })
  const screen = await openMenu()
  await expect
    .element(screen.getByRole('menuitem', { name: 'common.operation.edit' }))
    .toHaveAttribute('aria-disabled', 'true')
  await screen
    .getByRole('menuitem', { name: 'extend.systemManage.workspaces.exit.recover' })
    .click()
  const dialog = screen.getByRole('dialog')
  const row = dialog.getByRole('row', { name: /permission.group.app/ })
  await expect.element(row.getByText('17')).toBeVisible()
  await expect.element(row.getByText('3')).toBeVisible()
  await expect.element(dialog.getByText(/exit.revoked · 4/)).toBeVisible()
  for (const item of dialog.getByRole('checkbox').all()) await item.click()
  await dialog.getByRole('textbox').fill(branch.id)
  await dialog.getByRole('button', { name: 'extend.systemManage.workspaces.exit.recover' }).click()
  await expect.element(dialog).not.toBeInTheDocument()
  expect(
    api.console.systemManageExtend.workspaces.byWorkspaceId.recover.post,
  ).toHaveBeenCalledExactlyOnceWith(
    expect.objectContaining({
      params: { workspace_id: branch.id },
      body: {
        confirm_workspace_id: branch.id,
        review_version: review.review_version,
        checks: review.recovery_checks,
      },
    }),
  )
})

it('paginates and restarts workspace audit results with the selected action and operator', async () => {
  const dialog = await openReview('audit')
  await expect.element(dialog.getByText(/London manager/)).toBeVisible()
  await dialog.getByRole('button', { name: 'common.pagination.next' }).click()
  await expect.element(dialog.getByText(/London manager/)).not.toBeInTheDocument()
  await expect.element(dialog.getByText(new RegExp(accountId))).toBeVisible()
  await dialog.getByRole('combobox').click()
  await browserPage
    .getByRole('option', { name: 'extend.systemManage.workspaces.audit.updatePluginInstallation' })
    .click()
  await dialog.getByRole('searchbox').fill(' London ')
  await dialog.getByRole('button', { name: 'common.operation.search' }).click()
  await expect.element(dialog.getByText(/London manager/)).toBeVisible()
  expect(
    api.console.systemManageExtend.workspaces.byWorkspaceId.auditLogs.get,
  ).toHaveBeenLastCalledWith(
    expect.objectContaining({
      params: { workspace_id: branch.id },
      query: {
        page: 1,
        limit: 20,
        operator: 'London',
        action: 'managed_workspace.update_plugin_installation',
      },
    }),
  )
})

it('includes the selected day through its last local second', async () => {
  const dialog = await openReview('audit')
  await expect.element(dialog.getByText(/London manager/)).toBeVisible()
  const today = new Date()
  const start = Math.floor(today.setHours(0, 0, 0, 0) / 1000)
  const end = Math.floor(today.setHours(23, 59, 59, 999) / 1000)
  for (const date of [/time.picker.startDate/, /time.picker.endDate/]) {
    await dialog.getByRole('button', { name: date }).click()
    await browserPage.getByRole('gridcell').getByRole('button', { name: /today/i }).click()
  }
  await dialog.getByRole('button', { name: 'common.operation.search' }).click()
  await expect
    .element(dialog.getByText('knowledgeOverview.overview.last90Days'))
    .not.toBeInTheDocument()
  await expect
    .poll(
      () =>
        api.console.systemManageExtend.workspaces.byWorkspaceId.auditLogs.get.mock.lastCall?.[0]
          ?.query,
    )
    .toMatchObject({
      start_at: start,
      end_at: end,
    })
})
