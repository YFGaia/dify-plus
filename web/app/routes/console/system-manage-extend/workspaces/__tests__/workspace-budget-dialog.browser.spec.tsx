import type { ManagedWorkspace } from '../page'
import { render } from 'vitest-browser-react'
import { createConsoleQueryWrapper } from '@/test/console/query-data'
import { QueryClientTestProvider } from '@/test/console/query-provider'
import { apiError, setupFakeApi } from '@/test/fake-api'
import WorkspacesPage from '../page'

const workspaceId = '11111111-1111-4111-8111-111111111111'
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
const limit = '999999999.1234567'
const api = setupFakeApi(() => ({
  console: {
    systemManageExtend: {
      permissions: {
        get: () => ({ account_id: accountId, workspace_id: workspaceId, can_manage_system: true }),
      },
      workspaces: {
        get: () => ({ data: [workspace], page: 1, limit: 20, total: 1, has_more: false }),
        byWorkspaceId: {
          budget: {
            get: ({ params, query }) => {
              const month = query?.month ?? '2027-01'
              const current = month === '2027-01'
              return {
                workspace_id: params.workspace_id,
                month,
                timezone: 'Asia/Shanghai',
                current_month: current,
                monthly_limit_usd: current ? limit : null,
                used_usd: '1000000000.1234567',
                remaining_usd: current ? '-1.0000000' : null,
                charge_count: 24,
                unpriced_audio_count: 18,
                unpriced_model_count: current ? 37 : 0,
                personal_usage_usd: '600000000.0000000',
                key_usage_usd: '700000000.0000000',
                apps: current
                  ? [
                      {
                        app_id: 'legacy-app',
                        app_name: null,
                        used_usd: '15.0000001',
                        charge_count: 7,
                      },
                    ]
                  : [],
              }
            },
            put: () => ({ result: 'success' }),
          },
        },
      },
    },
  },
}))

async function openBudget() {
  const { queryClient } = createConsoleQueryWrapper({
    systemFeatures: { deployment_edition: 'COMMUNITY' },
    accountProfile: { id: accountId },
    currentWorkspace: { id: workspaceId, role: 'admin' },
  })
  const screen = await render(
    <QueryClientTestProvider queryClient={queryClient}>
      <WorkspacesPage />
    </QueryClientTestProvider>,
  )
  await screen.getByRole('button', { name: /moreActionsFor/ }).click()
  await screen
    .getByRole('menuitem', { name: 'extend.systemManage.workspaces.budget.title' })
    .click()
  const dialog = screen.getByRole('dialog')
  await expect.element(dialog.getByText('2027-01')).toBeVisible()
  return dialog
}

it('separates unpriced calls from spending and charge counts and makes previous years read-only', async () => {
  const dialog = await openBudget()
  for (const value of [
    '1000000000.1234567',
    '-1.0000000',
    '600000000.0000000',
    '700000000.0000000',
    'legacy-app',
    '18',
    '24',
    'extend.systemManage.workspaces.budget.unpricedModel',
    '37',
  ]) {
    await expect.element(dialog.getByText(value)).toBeVisible()
  }
  await expect.element(dialog.getByRole('button', { name: 'time.picker.nextMonth' })).toBeDisabled()
  await dialog.getByRole('button', { name: 'time.picker.previousMonth' }).click()
  await expect.element(dialog.getByText('2026-12')).toBeVisible()
  await expect.element(dialog.getByText('0')).toBeVisible()
  await expect.element(dialog.getByText('37')).not.toBeInTheDocument()
  await expect.element(dialog.getByText('common.noData')).toBeVisible()
  await expect.element(dialog.getByRole('textbox')).not.toBeInTheDocument()
  await expect
    .element(dialog.getByRole('button', { name: 'common.operation.save' }))
    .not.toBeInTheDocument()
  await dialog.getByRole('button', { name: 'time.picker.nextMonth' }).click()
  await expect.element(dialog.getByRole('textbox')).toHaveValue(limit)
})

it.each([
  ['0', '0'],
  ['', null],
])('writes %s without rounding or losing the previous limit', async (value, expected) => {
  const dialog = await openBudget()
  const field = dialog.getByRole('textbox')
  const save = dialog.getByRole('button', { name: 'common.operation.save' })
  await field.fill('0.00000001')
  await save.click()
  await expect
    .element(dialog.getByText('extend.systemManage.workspaces.budget.invalid'))
    .toBeVisible()
  await field.fill(value)
  await save.click()
  await expect.element(dialog).not.toBeInTheDocument()
  expect(
    api.console.systemManageExtend.workspaces.byWorkspaceId.budget.put,
  ).toHaveBeenCalledExactlyOnceWith(
    expect.objectContaining({
      params: { workspace_id: workspace.id },
      body: { expected_limit_usd: limit, monthly_limit_usd: expected },
    }),
  )
})

it('prevents overwriting a change by another administrator', async () => {
  const dialog = await openBudget()
  api.console.systemManageExtend.workspaces.byWorkspaceId.budget.put.mockImplementationOnce(() => {
    throw apiError({ status: 409, code: 'workspace_budget_conflict', message: 'Conflict' })
  })
  await dialog.getByRole('textbox').fill('10')
  const save = dialog.getByRole('button', { name: 'common.operation.save' })
  await save.click()
  await expect
    .element(dialog.getByRole('alert'))
    .toHaveTextContent('extend.systemManage.workspaces.dialog.conflict')
  await expect.element(save).toBeDisabled()
})

it('keeps the current month read-only for archived workspaces', async () => {
  api.console.systemManageExtend.workspaces.get.mockReturnValueOnce({
    data: [{ ...workspace, status: 'archive' }],
    page: 1,
    limit: 20,
    total: 1,
    has_more: false,
  })
  const dialog = await openBudget()
  await expect.element(dialog.getByRole('textbox')).not.toBeInTheDocument()
  await expect
    .element(dialog.getByRole('button', { name: 'common.operation.save' }))
    .not.toBeInTheDocument()
})
