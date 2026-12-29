import { fireEvent, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { renderWithConsoleQuery } from '@/test/console/query-data'
import QuotaManagementPage from '../page'

const { getQuotaListMock, setUserQuotaMock } = vi.hoisted(() => ({
  getQuotaListMock: vi.fn(),
  setUserQuotaMock: vi.fn(),
}))

// boundary: the layout handles system management admission.
vi.mock('@/features/system-management/access', () => ({
  useSystemManagementAccess: () => ({ accountId: 'account-1', workspaceId: 'workspace-1' }),
}))

// boundary: exercise the generated client and its query refresh policy without a server.
vi.mock('@/service/console/browser', () => ({
  consoleBrowserLink: {
    call: async (path: string[], input: unknown) => {
      switch (path.join('.')) {
        case 'systemManageExtend.quotaManagement.get':
          return getQuotaListMock(input)
        case 'systemManageExtend.quotaManagement.set.post':
          return setUserQuotaMock(input)
        default:
          throw new Error(`Unexpected API call: ${path.join('.')}`)
      }
    },
  },
}))

const mockList = {
  list: [
    {
      account_id: 'u-1',
      ranking: 1,
      name: 'Alice',
      email: 'alice@example.com',
      avatar: null,
      used_quota: 10,
      total_quota: 100,
      balance: 90,
    },
  ],
  total: 1,
  page: 1,
  page_size: 10,
}

describe('QuotaManagementPage', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    getQuotaListMock.mockResolvedValue(mockList)
    setUserQuotaMock.mockResolvedValue({ result: 'success' })
  })

  it('should fetch first page on initial render', async () => {
    renderWithConsoleQuery(<QuotaManagementPage />)

    await waitFor(() => {
      expect(getQuotaListMock).toHaveBeenCalledWith({
        query: { page: 1, page_size: 10, keyword: '' },
      })
    })

    expect(await screen.findByText('Alice')).toBeInTheDocument()
  })

  it('should block submit when quota input is invalid', async () => {
    renderWithConsoleQuery(<QuotaManagementPage />)

    await screen.findByText('Alice')

    fireEvent.click(screen.getByText('extend.systemManage.quota.action.edit'))

    const input = screen.getByPlaceholderText(
      'extend.systemManage.quota.editDialog.inputPlaceholder',
    )
    fireEvent.change(input, { target: { value: 'abc' } })
    fireEvent.click(screen.getByText('extend.systemManage.common.confirm'))

    expect(setUserQuotaMock).not.toHaveBeenCalled()
    expect(
      await screen.findByText('extend.systemManage.quota.editDialog.invalidInput'),
    ).toBeInTheDocument()
  })

  it('should refresh list after successful quota update', async () => {
    renderWithConsoleQuery(<QuotaManagementPage />)

    await screen.findByText('Alice')

    fireEvent.click(screen.getByText('extend.systemManage.quota.action.edit'))

    const input = screen.getByPlaceholderText(
      'extend.systemManage.quota.editDialog.inputPlaceholder',
    )
    fireEvent.change(input, { target: { value: '120' } })
    fireEvent.click(screen.getByText('extend.systemManage.common.confirm'))

    await waitFor(() => {
      expect(setUserQuotaMock).toHaveBeenCalledWith({ body: { account_id: 'u-1', quota: 120 } })
    })

    await waitFor(() => {
      expect(getQuotaListMock).toHaveBeenCalledTimes(2)
    })
  })
})
