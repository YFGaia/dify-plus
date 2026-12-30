import type { ResourcePolicyAuditResponse } from '@dify/contracts/api/console/resource-access-extend/types.gen'
import type { ConsoleClient } from '@/service/console'
import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { renderWithConsoleQuery } from '@/test/console/render'
import { createTestQueryClient } from '@/test/query-client'
import { PolicyAudit } from '../audit'

const audit = vi.hoisted(() => vi.fn<ConsoleClient['resourceAccessExtend']['audit']['get']>())
// boundary: replace the audit endpoint while preserving generated queries and runtime validation.
vi.mock('@/service/console', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/service/console')>()
  const { withConsoleResponses } = await import('@/test/console/service-responses')
  return {
    ...actual,
    consoleQuery: withConsoleResponses(actual.consoleQuery, {
      'resourceAccessExtend.audit.get': audit,
    }),
  }
})

const entry: ResourcePolicyAuditResponse['items'][number] = {
  app_id: 'app',
  name: 'Writer',
  actor_id: 'admin',
  revision: 5,
  action: 'restore',
  created_at: '2026-12-30T00:00:00Z',
  mode: 'selected',
  state: 'active',
  previous_mode: 'all',
  previous_state: 'shadow',
  changes: [
    { account_id: 'maria', before: 'user', after: 'publisher' },
    { account_id: 'old-account', before: 'reviewer', after: 'reviewer' },
  ],
}
const result = { workspace_id: 'team', has_more: true, items: [entry] }

function setup() {
  const onOpen = vi.fn()
  renderWithConsoleQuery(
    <PolicyAudit
      workspaceId="team"
      accountId="admin"
      apps={[{ app_id: 'app', name: 'Writer' }]}
      members={[
        { account_id: 'admin', name: 'Leo' },
        { account_id: 'maria', name: 'Maria' },
      ]}
      onOpen={onOpen}
    />,
    { queryClient: createTestQueryClient() },
  )
  return { user: userEvent.setup(), onOpen }
}

describe('Policy audit', () => {
  beforeEach(() => {
    audit.mockReset().mockResolvedValue(result)
  })

  it('explains the policy transition, member grants and re-joins, and opens the matching app', async () => {
    const { user, onOpen } = setup()
    const row = await screen.findByRole('listitem')
    expect(row).toHaveTextContent('Leo · permission.plus.restore')
    expect(row).toHaveTextContent(
      'permission.plus.all · permission.plus.shadow → permission.plus.selected · permission.plus.active',
    )
    await user.click(screen.getByText(/permission.changes.count/))
    expect(
      screen.getByText(/Maria · permission.plus.user → permission.plus.publisher/),
    ).toBeVisible()
    expect(screen.getByText(/…ccount · .*permission.plus.rebound/)).toBeVisible()
    await user.click(screen.getByRole('button', { name: /permission.checklist.manage.*Writer/ }))
    expect(onOpen).toHaveBeenCalledWith('app')
  })

  it('paginates, resets the page on filters and combines the actor and app', async () => {
    const { user } = setup()
    await user.click(await screen.findByRole('button', { name: 'common.pagination.next' }))
    expect(audit).toHaveBeenLastCalledWith({ query: { page: 2 } })
    await user.click(screen.getByRole('combobox', { name: 'permission.plus.allApps' }))
    await user.click(await screen.findByRole('option', { name: 'Writer' }))
    expect(audit).toHaveBeenLastCalledWith({ query: { page: 1, app_id: 'app' } })
    audit.mockResolvedValue({ ...result, items: [], has_more: false })
    await user.click(screen.getByRole('combobox', { name: 'permission.plus.allActors' }))
    await user.click(await screen.findByRole('option', { name: 'Maria' }))
    expect(audit).toHaveBeenLastCalledWith({ query: { page: 1, app_id: 'app', actor_id: 'maria' } })
    expect(await screen.findByText('common.noData')).toBeVisible()
    expect(screen.queryByRole('listitem')).not.toBeInTheDocument()
  })

  it('rejects a different workspace and distinguishes unavailable history on retry', async () => {
    audit.mockResolvedValueOnce({ ...result, workspace_id: 'other' }).mockResolvedValueOnce({
      ...result,
      items: [{ ...entry, previous_mode: null, previous_state: null, changes: [] }],
    })
    const { user } = setup()
    expect(await screen.findByRole('alert')).toBeVisible()
    expect(screen.queryByRole('listitem')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'common.operation.retry' }))
    expect(await screen.findByText('permission.plus.missingPrevious')).toBeVisible()
    expect(audit).toHaveBeenCalledTimes(2)
  })
})
