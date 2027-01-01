import { useQuery } from '@tanstack/react-query'
import { useSystemManagementAccess } from '@/features/system-management/access'
import { consoleQuery } from '@/service/console'
import { keepPreviousDataForKey } from '@/service/query-placeholder'

export function useManagedWorkspaceMembers(id: string, page: number, limit = 10) {
  const { accountId, workspaceId } = useSystemManagementAccess()
  const params = { workspace_id: id }
  const input = { params, query: { page, limit } }
  const read = consoleQuery.systemManageExtend.workspaces.byWorkspaceId.members.get
  const roster = useQuery(
    read.queryOptions({
      input,
      queryKey: [...read.queryKey({ input }), { accountId, workspaceId }],
      placeholderData: keepPreviousDataForKey([
        ...read.key({ input: { params } }),
        { accountId, workspaceId },
      ]),
      gcTime: 0,
      retry: false,
      meta: { errorToast: false },
    }),
  )
  return { roster, params, accountId }
}
