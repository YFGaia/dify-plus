import type { consoleClient } from '@/service/console'
import {
  AlertDialog,
  AlertDialogCancelButton,
  AlertDialogConfirmButton,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@langgenius/dify-ui/alert-dialog'
import { useMutation, useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { toast } from '@/app/notifications'
import { useSystemManagementAccess } from '@/features/system-management/access'
import { consoleQuery } from '@/service/console'

type CodeExecutionControlItem = Awaited<
  ReturnType<typeof consoleClient.systemManageExtend.codeExecutionControl.get>
>['items'][number]

const EMAIL_PATTERN = /^[^\s@]+@[^\s@][^\s.@]*\.[^\s@]+$/

const getErrorMessage = (e: unknown): string | undefined =>
  e instanceof Error ? e.message : undefined

const CodeExecutionControlPage = () => {
  const { t } = useTranslation(['extend', 'common'])

  const [email, setEmail] = useState('')
  const [inputError, setInputError] = useState('')
  const [deleteTarget, setDeleteTarget] = useState<CodeExecutionControlItem | null>(null)

  const { accountId, workspaceId } = useSystemManagementAccess()
  const operation = consoleQuery.systemManageExtend.codeExecutionControl
  const listQuery = useQuery(
    operation.get.queryOptions({
      queryKey: [...operation.get.queryKey(), { accountId, workspaceId }],
      gcTime: 0,
    }),
  )
  const addMutation = useMutation(operation.post.mutationOptions({ meta: { errorToast: false } }))
  const removeMutation = useMutation(
    operation.byRecordId.delete.mutationOptions({ meta: { errorToast: false } }),
  )

  const items = listQuery.data?.items ?? []

  const handleAdd = () => {
    const trimmed = email.trim()
    if (!EMAIL_PATTERN.test(trimmed)) {
      setInputError(t(($) => $['systemManage.codeExecutionControl.invalidEmail'], { ns: 'extend' }))
      return
    }
    addMutation.mutate(
      { body: { email: trimmed } },
      {
        onSuccess: (data) => {
          setEmail('')
          if (data.cache_synced === false)
            toast.warning(
              t(($) => $['systemManage.codeExecutionControl.cacheSyncWarning'], { ns: 'extend' }),
            )
          else
            toast.success(
              t(($) => $['systemManage.codeExecutionControl.addSuccess'], { ns: 'extend' }),
            )
        },
        onError: (e) => {
          toast.error(
            getErrorMessage(e) ||
              t(($) => $['systemManage.codeExecutionControl.addFailed'], { ns: 'extend' }),
          )
        },
      },
    )
  }

  const handleDeleteConfirm = () => {
    if (!deleteTarget) return
    removeMutation.mutate(
      { params: { record_id: deleteTarget.id } },
      {
        onSuccess: (data) => {
          setDeleteTarget(null)
          if (data.cache_synced === false)
            toast.warning(
              t(($) => $['systemManage.codeExecutionControl.cacheSyncWarning'], { ns: 'extend' }),
            )
          else
            toast.success(
              t(($) => $['systemManage.codeExecutionControl.deleteSuccess'], { ns: 'extend' }),
            )
        },
        onError: (e) => {
          setDeleteTarget(null)
          toast.error(
            getErrorMessage(e) ||
              t(($) => $['systemManage.codeExecutionControl.deleteFailed'], { ns: 'extend' }),
          )
        },
      },
    )
  }

  if (listQuery.isError)
    return <p role="alert">{t(($) => $['api.actionFailed'], { ns: 'common' })}</p>

  return (
    <div className="max-w-[800px]">
      <h1 className="mb-2 text-xl font-semibold text-text-primary">
        {t(($) => $['systemManage.codeExecutionControl.title'], { ns: 'extend' })}
      </h1>
      <p className="mb-6 text-sm text-text-tertiary">
        {t(($) => $['systemManage.codeExecutionControl.description'], { ns: 'extend' })}
      </p>

      {/* 添加名单 */}
      <div className="mb-4 flex items-start gap-2">
        <div className="flex-1">
          <input
            type="text"
            value={email}
            onChange={(e) => {
              setEmail(e.target.value)
              setInputError('')
            }}
            onKeyDown={(e) => {
              if (e.key === 'Enter') handleAdd()
            }}
            placeholder={t(($) => $['systemManage.codeExecutionControl.emailPlaceholder'], {
              ns: 'extend',
            })}
            className="w-full rounded-lg border border-components-input-border-active bg-components-input-bg-normal px-3 py-2 text-sm text-text-primary placeholder:text-text-quaternary focus:outline-none"
          />
          {inputError && <p className="mt-1 text-xs text-text-warning">{inputError}</p>}
        </div>
        <button
          type="button"
          onClick={handleAdd}
          disabled={addMutation.isPending}
          className="rounded-lg bg-components-button-primary-bg px-4 py-2 text-sm font-medium text-components-button-primary-text hover:bg-components-button-primary-bg-hover disabled:opacity-60"
        >
          {addMutation.isPending
            ? t(($) => $['systemManage.common.saving'], { ns: 'extend' })
            : t(($) => $['systemManage.codeExecutionControl.add'], { ns: 'extend' })}
        </button>
      </div>

      {/* 名单表格 */}
      <div className="overflow-hidden rounded-xl border border-divider-subtle bg-background-default-subtle">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-divider-subtle bg-background-section-burn">
              <th className="px-4 py-3 text-start font-medium text-text-tertiary">
                {t(($) => $['systemManage.codeExecutionControl.table.email'], { ns: 'extend' })}
              </th>
              <th className="px-4 py-3 text-start font-medium text-text-tertiary">
                {t(($) => $['systemManage.codeExecutionControl.table.createdAt'], { ns: 'extend' })}
              </th>
              <th className="px-4 py-3 text-end font-medium text-text-tertiary">
                {t(($) => $['systemManage.codeExecutionControl.table.actions'], { ns: 'extend' })}
              </th>
            </tr>
          </thead>
          <tbody>
            {listQuery.isLoading ? (
              <tr>
                <td colSpan={3} className="px-4 py-8 text-center text-text-tertiary">
                  {t(($) => $['systemManage.common.loading'], { ns: 'extend' })}
                </td>
              </tr>
            ) : items.length === 0 ? (
              <tr>
                <td colSpan={3} className="px-4 py-8 text-center text-text-tertiary">
                  {t(($) => $['systemManage.codeExecutionControl.empty'], { ns: 'extend' })}
                </td>
              </tr>
            ) : (
              items.map((item) => (
                <tr
                  key={item.id}
                  className="border-b border-divider-subtle last:border-0 hover:bg-background-default-hover"
                >
                  <td className="px-4 py-3 font-medium text-text-primary">{item.email}</td>
                  <td className="px-4 py-3 text-text-tertiary">
                    {item.created_at ? new Date(item.created_at).toLocaleString() : '—'}
                  </td>
                  <td className="px-4 py-3 text-end">
                    <button
                      type="button"
                      onClick={() => setDeleteTarget(item)}
                      className="text-sm text-text-destructive hover:underline"
                    >
                      {t(($) => $['systemManage.common.delete'], { ns: 'extend' })}
                    </button>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      {/* 删除确认 */}
      <AlertDialog
        open={!!deleteTarget}
        onOpenChange={(open) => {
          if (!open) setDeleteTarget(null)
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {t(($) => $['systemManage.codeExecutionControl.deleteConfirmTitle'], {
                ns: 'extend',
              })}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {t(($) => $['systemManage.codeExecutionControl.deleteConfirmContent'], {
                ns: 'extend',
                email: deleteTarget?.email ?? '',
              })}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancelButton disabled={removeMutation.isPending}>
              {t(($) => $['systemManage.common.cancel'], { ns: 'extend' })}
            </AlertDialogCancelButton>
            <AlertDialogConfirmButton
              loading={removeMutation.isPending}
              disabled={removeMutation.isPending}
              onClick={handleDeleteConfirm}
            >
              {t(($) => $['systemManage.common.confirm'], { ns: 'extend' })}
            </AlertDialogConfirmButton>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  )
}

export default CodeExecutionControlPage
