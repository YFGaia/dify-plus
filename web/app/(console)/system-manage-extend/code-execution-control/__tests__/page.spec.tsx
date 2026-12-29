import { fireEvent, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { toast } from '@/app/notifications'
import { renderWithConsoleQuery } from '@/test/console/query-data'
import CodeExecutionControlPage from '../page'

const { addEmail, listEmails, removeEmail } = vi.hoisted(() => ({
  addEmail: vi.fn(),
  listEmails: vi.fn(),
  removeEmail: vi.fn(),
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
        case 'systemManageExtend.codeExecutionControl.get':
          return listEmails()
        case 'systemManageExtend.codeExecutionControl.post':
          return addEmail(input)
        case 'systemManageExtend.codeExecutionControl.byRecordId.delete':
          return removeEmail(input)
        default:
          throw new Error(`Unexpected API call: ${path.join('.')}`)
      }
    },
  },
}))

// boundary: observe app notifications without mounting the global notification host.
vi.mock('@/app/notifications', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
  },
}))

const mockItem = {
  id: 'item-1',
  email: 'alice@example.com',
  created_by: 'account-1',
  created_at: '2026-07-01T10:00:00Z',
}

const renderPage = () => renderWithConsoleQuery(<CodeExecutionControlPage />)

describe('CodeExecutionControlPage', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    listEmails.mockResolvedValue({ items: [mockItem] })
    addEmail.mockResolvedValue({ result: 'success', item: mockItem, cache_synced: true })
    removeEmail.mockResolvedValue({ result: 'success', cache_synced: true })
  })

  describe('Rendering', () => {
    it('should render authorized emails returned by the list query', async () => {
      renderPage()

      expect(await screen.findByText('alice@example.com')).toBeInTheDocument()
      expect(screen.getByText(/codeExecutionControl\.description/)).toBeInTheDocument()
    })

    it('should show empty state when the list is empty', async () => {
      listEmails.mockResolvedValue({ items: [] })

      renderPage()

      expect(await screen.findByText(/codeExecutionControl\.empty/)).toBeInTheDocument()
    })
  })

  describe('Add email', () => {
    it('should add a valid email and refresh the list', async () => {
      renderPage()
      await screen.findByText('alice@example.com')

      fireEvent.change(screen.getByPlaceholderText(/emailPlaceholder/), {
        target: { value: 'bob@example.com' },
      })
      fireEvent.click(screen.getByRole('button', { name: /codeExecutionControl\.add$/ }))

      await waitFor(() => {
        expect(addEmail).toHaveBeenCalledWith({ body: { email: 'bob@example.com' } })
      })
      await waitFor(() => {
        expect(listEmails).toHaveBeenCalledTimes(2)
      })
      expect(toast.success).toHaveBeenCalled()
    })

    it('should block submit and show validation error when email format is invalid', async () => {
      renderPage()
      await screen.findByText('alice@example.com')

      fireEvent.change(screen.getByPlaceholderText(/emailPlaceholder/), {
        target: { value: 'not-an-email' },
      })
      fireEvent.click(screen.getByRole('button', { name: /codeExecutionControl\.add$/ }))

      expect(addEmail).not.toHaveBeenCalled()
      expect(screen.getByText(/codeExecutionControl\.invalidEmail/)).toBeInTheDocument()
    })

    it('should show error toast when backend rejects a duplicate email', async () => {
      addEmail.mockRejectedValue(new Error('email already exists'))

      renderPage()
      await screen.findByText('alice@example.com')

      fireEvent.change(screen.getByPlaceholderText(/emailPlaceholder/), {
        target: { value: 'alice@example.com' },
      })
      fireEvent.click(screen.getByRole('button', { name: /codeExecutionControl\.add$/ }))

      await waitFor(() => {
        expect(toast.error).toHaveBeenCalledWith('email already exists')
      })
    })

    it('should show warning toast when cache sync fails after add', async () => {
      addEmail.mockResolvedValue({ result: 'success', item: mockItem, cache_synced: false })

      renderPage()
      await screen.findByText('alice@example.com')

      fireEvent.change(screen.getByPlaceholderText(/emailPlaceholder/), {
        target: { value: 'bob@example.com' },
      })
      fireEvent.click(screen.getByRole('button', { name: /codeExecutionControl\.add$/ }))

      await waitFor(() => {
        expect(toast.warning).toHaveBeenCalled()
      })
      expect(toast.success).not.toHaveBeenCalled()
    })
  })

  describe('Delete email', () => {
    it('should delete an email after confirming the dialog', async () => {
      renderPage()
      await screen.findByText('alice@example.com')

      fireEvent.click(screen.getByRole('button', { name: /common\.delete/ }))

      const dialog = await screen.findByRole('alertdialog')
      expect(dialog).toBeInTheDocument()

      fireEvent.click(screen.getByRole('button', { name: /common\.confirm/ }))

      await waitFor(() => {
        expect(removeEmail).toHaveBeenCalledWith({ params: { record_id: 'item-1' } })
      })
      await waitFor(() => {
        expect(listEmails).toHaveBeenCalledTimes(2)
      })
      expect(toast.success).toHaveBeenCalled()
    })

    it('should not delete when cancelling the confirm dialog', async () => {
      renderPage()
      await screen.findByText('alice@example.com')

      fireEvent.click(screen.getByRole('button', { name: /common\.delete/ }))
      await screen.findByRole('alertdialog')

      fireEvent.click(screen.getByRole('button', { name: /common\.cancel/ }))

      await waitFor(() => {
        expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
      })
      expect(removeEmail).not.toHaveBeenCalled()
    })
  })
})
