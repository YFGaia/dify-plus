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
import { useSystemManagementAccess } from '@/features/system-management/access'
import { consoleQuery } from '@/service/console'

type ForwardToken = Awaited<
  ReturnType<typeof consoleClient.systemManageExtend.forwardTokens.get>
>['tokens'][number]

const ForwardTokenList = () => {
  const { t } = useTranslation(['extend', 'common'])
  const { accountId, workspaceId } = useSystemManagementAccess()
  const operation = consoleQuery.systemManageExtend.forwardTokens
  const {
    data,
    isPending: loading,
    isError,
  } = useQuery(
    operation.get.queryOptions({
      queryKey: [...operation.get.queryKey(), { accountId, workspaceId }],
      gcTime: 0,
    }),
  )
  const tokens = data?.tokens ?? []
  const [showAdd, setShowAdd] = useState(false)
  const [newName, setNewName] = useState('')
  const [deleteTarget, setDeleteTarget] = useState<ForwardToken | null>(null)
  const { mutate: create, isPending: creating } = useMutation(
    operation.post.mutationOptions({
      gcTime: 0,
      onSuccess: () => {
        setNewName('')
        setShowAdd(false)
      },
    }),
  )
  const { mutate: remove, isPending: deleting } = useMutation(
    operation.bySeq.delete.mutationOptions({ onSuccess: () => setDeleteTarget(null) }),
  )
  const handleCreate = () => {
    if (newName.trim() && !creating) create({ body: { name: newName.trim() } })
  }
  const handleDeleteConfirm = () => {
    if (deleteTarget && !deleting) remove({ params: { seq: deleteTarget.seq } })
  }
  if (isError) return <p role="alert">{t(($) => $['api.actionFailed'], { ns: 'common' })}</p>
  if (loading)
    return (
      <div className="text-text-tertiary">
        {t(($) => $['systemManage.common.loading'], { ns: 'extend' })}
      </div>
    )

  return (
    <div className="max-w-[800px]">
      {/* 新增按钮 */}
      <div className="mb-4 flex items-center justify-between">
        <h3 className="text-base font-medium text-text-primary">
          {t(($) => $['systemManage.forwardToken.title'], { ns: 'extend' })}
        </h3>
        <button
          type="button"
          onClick={() => setShowAdd(!showAdd)}
          className="rounded-lg bg-components-button-primary-bg px-3 py-1.5 text-sm font-medium text-components-button-primary-text hover:bg-components-button-primary-bg-hover"
        >
          {t(($) => $['systemManage.forwardToken.addToken'], { ns: 'extend' })}
        </button>
      </div>

      {/* 新增表单 */}
      {showAdd && (
        <div className="mb-4 flex items-center gap-3 rounded-lg border border-divider-subtle bg-background-default p-3">
          <input
            type="text"
            value={newName}
            onChange={(e) => setNewName(e.target.value)}
            placeholder={t(($) => $['systemManage.forwardToken.enterName'], { ns: 'extend' })}
            className="flex-1 rounded-lg border border-components-input-border-active bg-components-input-bg-normal px-3 py-1.5 text-sm text-text-primary focus-visible:outline-2 focus-visible:outline-state-accent-solid"
            onKeyDown={(e) => e.key === 'Enter' && handleCreate()}
          />
          <button
            type="button"
            onClick={handleCreate}
            disabled={creating || !newName.trim()}
            className="rounded-lg bg-components-button-primary-bg px-3 py-1.5 text-sm font-medium text-components-button-primary-text hover:bg-components-button-primary-bg-hover disabled:opacity-50"
          >
            {t(($) => $['systemManage.common.create'], { ns: 'extend' })}
          </button>
          <button
            type="button"
            onClick={() => {
              setShowAdd(false)
              setNewName('')
            }}
            className="rounded-lg border border-components-button-secondary-border px-3 py-1.5 text-sm text-text-secondary hover:bg-state-base-hover"
          >
            {t(($) => $['systemManage.common.cancel'], { ns: 'extend' })}
          </button>
        </div>
      )}

      {/* Token 列表 */}
      {tokens.length === 0 ? (
        <div className="py-12 text-center text-sm text-text-tertiary">
          {t(($) => $['systemManage.forwardToken.empty'], { ns: 'extend' })}
        </div>
      ) : (
        <div className="overflow-hidden rounded-lg border border-divider-subtle">
          <table className="w-full">
            <thead>
              <tr className="border-b border-divider-subtle bg-background-default-subtle">
                <th className="px-4 py-2.5 text-start text-xs font-medium text-text-tertiary">
                  {t(($) => $['systemManage.forwardToken.name'], { ns: 'extend' })}
                </th>
                <th className="px-4 py-2.5 text-start text-xs font-medium text-text-tertiary">
                  {t(($) => $['systemManage.forwardToken.token'], { ns: 'extend' })}
                </th>
                <th className="px-4 py-2.5 text-start text-xs font-medium text-text-tertiary">
                  {t(($) => $['systemManage.forwardToken.createdAt'], { ns: 'extend' })}
                </th>
                <th className="px-4 py-2.5 text-end text-xs font-medium text-text-tertiary">
                  {t(($) => $['systemManage.forwardToken.actions'], { ns: 'extend' })}
                </th>
              </tr>
            </thead>
            <tbody>
              {tokens.map((token) => (
                <tr
                  key={token.seq}
                  className="border-b border-divider-subtle last:border-b-0 hover:bg-state-base-hover"
                >
                  <td className="px-4 py-3 text-sm text-text-primary">{token.name}</td>
                  <td className="px-4 py-3 font-mono text-xs text-text-secondary">
                    {token.token.substring(0, 16)}
                    ...
                  </td>
                  <td className="px-4 py-3 text-sm text-text-tertiary">
                    {new Date(token.created_at).toLocaleString()}
                  </td>
                  <td className="px-4 py-3 text-end">
                    <button
                      type="button"
                      onClick={() => setDeleteTarget(token)}
                      className="text-sm text-text-destructive hover:text-text-destructive-secondary"
                    >
                      {t(($) => $['systemManage.common.delete'], { ns: 'extend' })}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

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
              {t(($) => $['systemManage.common.delete'], { ns: 'extend' })}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {t(($) => $['systemManage.forwardToken.deleteConfirm'], { ns: 'extend' })}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancelButton disabled={deleting}>
              {t(($) => $['systemManage.common.cancel'], { ns: 'extend' })}
            </AlertDialogCancelButton>
            <AlertDialogConfirmButton
              loading={deleting}
              disabled={deleting}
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

export default ForwardTokenList
