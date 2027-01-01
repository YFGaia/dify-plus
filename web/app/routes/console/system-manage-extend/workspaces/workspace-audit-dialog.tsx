import type { ManagedWorkspaceAction } from '@dify/contracts/api/console/system-manage-extend/types.gen'
import type { ManagedWorkspace } from './page'
import { Button } from '@langgenius/dify-ui/button'
import {
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogHeaderCloseButton,
  DialogTitle,
} from '@langgenius/dify-ui/dialog'
import {
  Select,
  SelectIcon,
  SelectItem,
  SelectItemIndicator,
  SelectItemText,
  SelectLabel,
  SelectList,
  SelectPopup,
  SelectPortal,
  SelectPositioner,
  SelectTrigger,
  SelectValue,
} from '@langgenius/dify-ui/select'
import { useQuery } from '@tanstack/react-query'
import dayjs from 'dayjs'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { SearchInput } from '@/app/components/base/search-input'
import { ToolDatePicker } from '@/app/components/tools/parameters/tool-date-picker'
import { useSystemManagementAccess } from '@/features/system-management/access'
import { consoleQuery } from '@/service/console'
import { keepPreviousDataForKey } from '@/service/query-placeholder'

type Filters = {
  operator: string
  action: ManagedWorkspaceAction | 'all'
  start: string
  end: string
}
const empty: Filters = { operator: '', action: 'all', start: '', end: '' }

export function WorkspaceAuditDialog({ workspace }: { workspace: ManagedWorkspace }) {
  const { t, i18n } = useTranslation([
    'extend',
    'common',
    'time',
    'permission',
    'dataset',
    'workflow',
    'knowledgeOverview',
    'accountSettings',
  ])
  const { accountId, workspaceId } = useSystemManagementAccess()
  const [draft, setDraft] = useState(empty)
  const [filter, setFilter] = useState(empty)
  const [page, setPage] = useState(1)
  const operation = consoleQuery.systemManageExtend.workspaces.byWorkspaceId.auditLogs.get
  const params = { workspace_id: workspace.id }
  const input = {
    params,
    query: {
      page,
      limit: 20,
      ...(filter.operator.trim() && { operator: filter.operator.trim() }),
      ...(filter.action !== 'all' && { action: filter.action }),
      ...(filter.start && { start_at: dayjs(filter.start).startOf('day').unix() }),
      ...(filter.end && { end_at: dayjs(filter.end).endOf('day').unix() }),
    },
  }
  const logs = useQuery(
    operation.queryOptions({
      input,
      queryKey: [...operation.queryKey({ input }), { accountId, workspaceId }],
      placeholderData: keepPreviousDataForKey([
        ...operation.key({ input: { params } }),
        { accountId, workspaceId },
      ]),
      gcTime: 0,
      retry: false,
      meta: { errorToast: false },
    }),
  )
  const labels: Record<ManagedWorkspaceAction, string> = {
    'managed_workspace.exit': t(($) => $['systemManage.workspaces.exit.submit']),
    'managed_workspace.recover': t(($) => $['systemManage.workspaces.exit.recover']),
    'managed_workspace.grant_credential': t(
      ($) => $['systemManage.workspaces.audit.grantCredential'],
    ),
    'managed_workspace.revoke_credential': t(
      ($) => $['systemManage.workspaces.audit.revokeCredential'],
    ),
    'managed_workspace.create': t(($) => $['workspace.create.title'], { ns: 'common' }),
    'managed_workspace.rename': t(($) => $['operation.rename'], { ns: 'common' }),
    'managed_workspace.archive': t(($) => $['batchAction.archive'], { ns: 'dataset' }),
    'managed_workspace.restore': t(($) => $['common.restore'], { ns: 'workflow' }),
    'managed_workspace.update_permissions': t(($) => $['permissionSet.permissions'], {
      ns: 'permission',
    }),
    'managed_workspace.add_member': t(($) => $['systemManage.workspaces.add']),
    'managed_workspace.transfer_owner': t(($) => $['systemManage.workspaces.transferOwner']),
    'managed_workspace.update_budget': t(($) => $['systemManage.workspaces.audit.budget']),
    'managed_workspace.update_plugin_installation': t(
      ($) => $['systemManage.workspaces.audit.updatePluginInstallation'],
    ),
  }
  const actions = {
    all: t(($) => $['personalAccessToken.all'], { ns: 'accountSettings' }),
    ...labels,
  }
  const start = t(($) => $['picker.startDate'], { ns: 'time' })
  const end = t(($) => $['picker.endDate'], { ns: 'time' })
  const operator = t(($) => $['plus.operator'], { ns: 'permission' })
  const time = new Intl.DateTimeFormat(i18n.language, { dateStyle: 'medium', timeStyle: 'medium' })
  const { data } = logs
  return (
    <DialogContent className="w-160">
      <DialogHeader>
        <DialogTitle>{t(($) => $['systemManage.workspaces.audit.title'])}</DialogTitle>
        <DialogDescription>
          <span className="break-all">
            {workspace.name} · {workspace.id}
          </span>
        </DialogDescription>
        <DialogHeaderCloseButton aria-label={t(($) => $['operation.close'], { ns: 'common' })} />
      </DialogHeader>
      <DialogBody>
        <form
          role="search"
          className="grid grid-cols-2 items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault()
            setFilter(draft)
            setPage(1)
          }}
        >
          <SearchInput
            value={draft.operator}
            onValueChange={(value) => setDraft({ ...draft, operator: value })}
            aria-label={operator}
            placeholder={operator}
          />
          <Select<Filters['action']>
            items={actions}
            value={draft.action}
            onValueChange={(value) => {
              if (value) setDraft({ ...draft, action: value })
            }}
          >
            <SelectLabel className="sr-only">
              {t(($) => $['accessRule.actions'], { ns: 'permission' })}
            </SelectLabel>
            <SelectTrigger>
              <SelectValue />
              <SelectIcon />
            </SelectTrigger>
            <SelectPortal>
              <SelectPositioner>
                <SelectPopup>
                  <SelectList>
                    {Object.entries(actions).map(([value, label]) => (
                      <SelectItem key={value} value={value}>
                        <SelectItemText>{label}</SelectItemText>
                        <SelectItemIndicator />
                      </SelectItem>
                    ))}
                  </SelectList>
                </SelectPopup>
              </SelectPositioner>
            </SelectPortal>
          </Select>
          <ToolDatePicker
            value={draft.start}
            aria-label={start}
            placeholder={start}
            maxDate={draft.end || undefined}
            onChange={(value) => setDraft({ ...draft, start: value })}
          />
          <ToolDatePicker
            value={draft.end}
            aria-label={end}
            placeholder={end}
            minDate={draft.start || undefined}
            onChange={(value) => setDraft({ ...draft, end: value })}
          />
          <div className="col-span-2 flex flex-wrap items-center justify-end gap-2">
            {!filter.start && !filter.end && (
              <span className="me-auto system-xs-regular text-text-tertiary">
                {t(($) => $['overview.last90Days'], { ns: 'knowledgeOverview' })}
              </span>
            )}
            <Button
              onClick={() => {
                setPage(1)
                setFilter(empty)
                setDraft(empty)
              }}
            >
              {t(($) => $['operation.reset'], { ns: 'common' })}
            </Button>
            <Button type="submit" variant="primary">
              {t(($) => $['operation.search'], { ns: 'common' })}
            </Button>
          </div>
        </form>
        <div
          className="mt-3 h-72 overflow-y-auto border-t border-divider-subtle system-sm-regular"
          aria-busy={logs.isFetching}
        >
          {logs.isError ? (
            <div role="alert">
              {t(($) => $['api.actionFailed'], { ns: 'common' })}
              <Button onClick={() => void logs.refetch()}>
                {t(($) => $['operation.retry'], { ns: 'common' })}
              </Button>
            </div>
          ) : !data ? (
            <p role="status">{t(($) => $.loading, { ns: 'common' })}</p>
          ) : !data.data.length ? (
            <p>{t(($) => $.noData, { ns: 'common' })}</p>
          ) : (
            <ol className="divide-y divide-divider-subtle">
              {data.data.map((event) => (
                <li key={event.id} className="py-2">
                  <div className="flex flex-wrap items-center justify-between gap-1">
                    <span className="system-sm-medium text-text-primary">
                      {labels[event.action]}
                    </span>
                    <time
                      className="system-xs-regular text-text-tertiary"
                      dateTime={new Date(event.created_at * 1000).toISOString()}
                    >
                      {time.format(event.created_at * 1000)}
                    </time>
                  </div>
                  <p className="system-xs-regular break-all text-text-secondary">
                    {operator} · {event.operator_name && <>{event.operator_name} · </>}
                    {event.operator_id}
                  </p>
                </li>
              ))}
            </ol>
          )}
        </div>
      </DialogBody>
      {data && data.total > data.limit && !logs.isError && (
        <DialogFooter>
          <Button disabled={page === 1 || logs.isPlaceholderData} onClick={() => setPage(page - 1)}>
            {t(($) => $['pagination.previous'], { ns: 'common' })}
          </Button>
          <span className="self-center system-sm-regular">
            {data.page} / {Math.ceil(data.total / data.limit)}
          </span>
          <Button
            disabled={!data.has_more || logs.isPlaceholderData}
            onClick={() => setPage(page + 1)}
          >
            {t(($) => $['pagination.next'], { ns: 'common' })}
          </Button>
        </DialogFooter>
      )}
    </DialogContent>
  )
}
