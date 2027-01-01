import type { consoleClient } from '@/service/console'
import { Button } from '@langgenius/dify-ui/button'
import {
  createDialogHandle,
  Dialog,
  DialogBody,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@langgenius/dify-ui/dialog'
import { IconButton } from '@langgenius/dify-ui/icon-button'
import { Menu, MenuContent, MenuItem, MenuTrigger } from '@langgenius/dify-ui/menu'
import { keepPreviousData, useQuery, useSuspenseQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  Pagination,
  PaginationContent,
  PaginationNavigation,
  PaginationNext,
  PaginationPageJump,
  PaginationPageList,
  PaginationPrevious,
} from '@/app/components/base/pagination'
import { SearchInput } from '@/app/components/base/search-input'
import { WorkspaceForm } from '@/app/components/main-nav/components/create-managed-workspace'
import { systemFeaturesQueryOptions } from '@/features/system-features/client'
import { useSystemManagementAccess } from '@/features/system-management/access'
import { consoleQuery } from '@/service/console'
import { WorkspaceActionDialog } from './workspace-action-dialog'
import { WorkspaceAuditDialog } from './workspace-audit-dialog'
import { WorkspaceBudgetDialog } from './workspace-budget-dialog'
import { WorkspaceCredentialsDialog } from './workspace-credentials-dialog'
import { WorkspaceExitDialog } from './workspace-exit-dialog'
import { WorkspaceResourcesDialog } from './workspace-resources-dialog'
import { WorkspaceTransferDialog } from './workspace-transfer-dialog'

export type ManagedWorkspace = Awaited<
  ReturnType<typeof consoleClient.systemManageExtend.workspaces.get>
>['data'][number]

type WorkspaceAction = {
  workspace: ManagedWorkspace
  action:
    | 'edit'
    | 'members'
    | 'add'
    | 'transfer'
    | 'resources'
    | 'credentials'
    | 'budget'
    | 'audit'
    | 'exit'
}

const pageSize = 20

function CreateWorkspaceDialog() {
  const { t } = useTranslation(['common'])
  const [handle] = useState(() => createDialogHandle())
  return (
    <Dialog handle={handle}>
      <DialogTrigger render={<Button variant="primary" />}>
        <span className="i-ri-add-line size-4" aria-hidden />
        {t(($) => $['workspace.create.title'])}
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t(($) => $['workspace.create.title'])}</DialogTitle>
        </DialogHeader>
        <DialogBody>
          <WorkspaceForm onClose={() => handle.close()} />
        </DialogBody>
      </DialogContent>
    </Dialog>
  )
}

function WorkspaceMenu({
  workspace,
  disabled,
  localRoles,
  onAction,
}: {
  workspace: ManagedWorkspace
  disabled: boolean
  localRoles: boolean
  onAction: (action: WorkspaceAction) => void
}) {
  const { t } = useTranslation(['extend', 'common'])
  const locked = disabled || !localRoles || workspace.is_initial || workspace.status !== 'normal'
  return (
    <Menu>
      <MenuTrigger
        disabled={disabled}
        render={
          <IconButton
            aria-label={t(($) => $['operation.moreActionsFor'], {
              ns: 'common',
              name: workspace.name,
            })}
          >
            <span aria-hidden className="i-ri-more-fill size-4" />
          </IconButton>
        }
      />
      <MenuContent align="end">
        <MenuItem
          disabled={disabled || workspace.is_exited}
          onClick={() => onAction({ workspace, action: 'edit' })}
        >
          {t(($) => $['operation.edit'], { ns: 'common' })}
        </MenuItem>
        <MenuItem disabled={disabled} onClick={() => onAction({ workspace, action: 'members' })}>
          {t(($) => $['systemManage.workspaces.members'])}
        </MenuItem>
        <MenuItem
          disabled={locked || !workspace.allow_member_invite}
          onClick={() => onAction({ workspace, action: 'add' })}
        >
          {t(($) => $['systemManage.workspaces.add'])}
        </MenuItem>
        <MenuItem
          disabled={locked || !workspace.owner}
          onClick={() => onAction({ workspace, action: 'transfer' })}
        >
          {t(($) => $['systemManage.workspaces.transferOwner'])}
        </MenuItem>
        <MenuItem disabled={disabled} onClick={() => onAction({ workspace, action: 'resources' })}>
          {t(($) => $['systemManage.workspaces.resources.title'])}
        </MenuItem>
        {!workspace.is_initial && (
          <MenuItem
            disabled={disabled}
            onClick={() => onAction({ workspace, action: 'credentials' })}
          >
            {t(($) => $['systemManage.workspaces.credentials.title'])}
          </MenuItem>
        )}
        <MenuItem disabled={disabled} onClick={() => onAction({ workspace, action: 'budget' })}>
          {t(($) => $['systemManage.workspaces.budget.title'])}
        </MenuItem>
        <MenuItem disabled={disabled} onClick={() => onAction({ workspace, action: 'audit' })}>
          {t(($) => $['systemManage.workspaces.audit.title'])}
        </MenuItem>
        <MenuItem disabled={disabled} onClick={() => onAction({ workspace, action: 'exit' })}>
          {workspace.is_exited
            ? t(($) => $['systemManage.workspaces.exit.recover'])
            : t(($) => $['systemManage.workspaces.exit.title'])}
        </MenuItem>
      </MenuContent>
    </Menu>
  )
}

export default function WorkspacesPage() {
  const { t, i18n } = useTranslation(['extend', 'common', 'navigation'])
  const { canManageSystem, accountId, workspaceId, isPending } = useSystemManagementAccess()
  const { data: features } = useSuspenseQuery(systemFeaturesQueryOptions())
  const allowed = canManageSystem && features.deployment_edition === 'COMMUNITY'
  const [dialog] = useState(() => createDialogHandle<WorkspaceAction>())
  // Search can contain a personal email address. Keep it out of browser history.
  const [draft, setDraft] = useState('')
  const [keyword, setKeyword] = useState('')
  const [page, setPage] = useState(1)
  const operation = consoleQuery.systemManageExtend.workspaces.get
  const input = { query: { keyword, page, limit: pageSize } }
  const result = useQuery(
    operation.queryOptions({
      input,
      queryKey: [...operation.queryKey({ input }), { accountId, workspaceId }],
      enabled: allowed,
      placeholderData: keepPreviousData,
      retry: false,
      gcTime: 0,
      meta: { errorToast: false },
    }),
  )
  if (isPending) return null
  if (!allowed) return <p role="alert">{t(($) => $['systemManage.common.noPermission'])}</p>
  const search = (value: string) => {
    setPage(1)
    setKeyword(value.trim())
  }
  const date = new Intl.DateTimeFormat(i18n.language, { dateStyle: 'medium' })
  const title = t(($) => $['systemManage.menu.workspaces'])
  const searchLabel = t(($) => $['systemManage.workspaces.search'])
  const data = result.data
  return (
    <section aria-label={title} className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="title-xl-semi-bold text-text-primary">
          {title}
          {data && <span className="ms-2 system-sm-medium text-text-tertiary">{data.total}</span>}
        </h1>
        <CreateWorkspaceDialog />
      </div>
      <form
        role="search"
        className="flex flex-wrap items-center gap-2"
        onSubmit={(event) => {
          event.preventDefault()
          search(draft)
        }}
      >
        <SearchInput
          value={draft}
          aria-label={searchLabel}
          placeholder={searchLabel}
          className="w-88 max-w-full"
          onValueChange={(value) => {
            setDraft(value)
            if (!value) search('')
          }}
        />
        <Button type="submit">{t(($) => $['operation.search'], { ns: 'common' })}</Button>
        <Button
          variant="ghost"
          onClick={() => {
            setDraft('')
            search('')
          }}
        >
          {t(($) => $['operation.reset'], { ns: 'common' })}
        </Button>
      </form>
      <div className="overflow-x-auto rounded-xl border border-divider-subtle bg-background-default">
        <table
          aria-label={title}
          aria-busy={result.isFetching}
          className="w-full min-w-180 text-start system-sm-regular text-text-secondary"
        >
          <thead className="bg-background-default-subtle system-xs-medium text-text-tertiary">
            <tr className="*:px-3 *:py-2 *:text-start">
              <th>{t(($) => $['workspace.create.name'], { ns: 'common' })}</th>
              <th>{t(($) => $['systemManage.workspaces.owner'])}</th>
              <th>{t(($) => $['settings.members'], { ns: 'navigation' })}</th>
              <th>{t(($) => $['systemManage.workspaces.status'])}</th>
              <th>{t(($) => $['mainNav.workspace.sort.createdTime'], { ns: 'navigation' })}</th>
              <th>{t(($) => $['systemManage.quota.table.actions'])}</th>
            </tr>
          </thead>
          <tbody>
            {result.isError ? (
              <tr>
                <td colSpan={6} className="h-36 text-center">
                  <div role="alert">{t(($) => $['api.actionFailed'], { ns: 'common' })}</div>
                  <Button onClick={() => void result.refetch()}>
                    {t(($) => $['operation.retry'], { ns: 'common' })}
                  </Button>
                </td>
              </tr>
            ) : !data?.data.length ? (
              <tr>
                <td colSpan={6} className="h-36 text-center text-text-tertiary">
                  {result.isPending
                    ? t(($) => $['systemManage.common.loading'])
                    : t(($) => $['mainNav.workspace.noResults'], { ns: 'navigation' })}
                </td>
              </tr>
            ) : (
              data.data.map((workspace) => (
                <tr
                  key={workspace.id}
                  className="border-t border-divider-subtle *:px-3 *:py-3 hover:bg-state-base-hover"
                >
                  <td>
                    <div className="max-w-80 system-sm-medium wrap-anywhere text-text-primary">
                      {workspace.name}
                      {workspace.is_initial && (
                        <span className="ms-2 rounded-md bg-state-accent-active px-1.5 py-0.5 system-xs-medium text-text-accent">
                          {t(($) => $['systemManage.workspaces.initial'])}
                        </span>
                      )}
                    </div>
                    <div dir="ltr" className="system-xs-regular text-text-tertiary">
                      {workspace.id}
                    </div>
                  </td>
                  <td className="max-w-64 wrap-anywhere">
                    {workspace.owner ? (
                      <>
                        {workspace.owner.name}
                        <div dir="ltr" className="system-xs-regular text-text-tertiary">
                          {workspace.owner.email}
                        </div>
                      </>
                    ) : (
                      '—'
                    )}
                  </td>
                  <td>{workspace.member_count}</td>
                  <td>
                    {workspace.is_exited
                      ? t(($) => $['systemManage.workspaces.exit.exited'])
                      : workspace.status === 'normal'
                        ? t(($) => $['systemManage.workspaces.active'])
                        : t(($) => $['systemManage.workspaces.archived'])}
                  </td>
                  <td>{date.format(workspace.created_at * 1000)}</td>
                  <td>
                    <WorkspaceMenu
                      workspace={workspace}
                      disabled={result.isPlaceholderData}
                      localRoles={!features.rbac_enabled}
                      onAction={(action) => dialog.openWithPayload(action)}
                    />
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
      {data && data.total > pageSize && !result.isError && (
        <Pagination
          page={page}
          totalPages={Math.ceil(data.total / pageSize)}
          onPageChange={setPage}
        >
          <PaginationContent>
            <PaginationNavigation>
              <PaginationPrevious />
              <PaginationPageJump />
              <PaginationNext />
            </PaginationNavigation>
            <PaginationPageList />
          </PaginationContent>
        </Pagination>
      )}
      <Dialog handle={dialog}>
        {({ payload }) => {
          if (!payload) return null
          const { workspace, action } = payload
          const onClose = () => dialog.close()
          switch (action) {
            case 'transfer':
              return <WorkspaceTransferDialog workspace={workspace} onClose={onClose} />
            case 'resources':
              return <WorkspaceResourcesDialog workspace={workspace} onClose={onClose} />
            case 'credentials':
              return <WorkspaceCredentialsDialog workspace={workspace} onClose={onClose} />
            case 'budget':
              return <WorkspaceBudgetDialog workspace={workspace} onClose={onClose} />
            case 'audit':
              return <WorkspaceAuditDialog workspace={workspace} />
            case 'exit':
              return <WorkspaceExitDialog workspace={workspace} onClose={onClose} />
            default:
              return (
                <WorkspaceActionDialog workspace={workspace} action={action} onClose={onClose} />
              )
          }
        }}
      </Dialog>
    </section>
  )
}
