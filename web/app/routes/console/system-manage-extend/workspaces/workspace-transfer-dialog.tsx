import type { ManagedWorkspace } from './page'
import { Button } from '@langgenius/dify-ui/button'
import { Checkbox } from '@langgenius/dify-ui/checkbox'
import {
  DialogBody,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogHeaderCloseButton,
  DialogTitle,
} from '@langgenius/dify-ui/dialog'
import { Field, FieldItem, FieldLabel } from '@langgenius/dify-ui/field'
import { Fieldset, FieldsetLegend } from '@langgenius/dify-ui/fieldset'
import { Form } from '@langgenius/dify-ui/form'
import { Radio, RadioGroup } from '@langgenius/dify-ui/radio-group'
import { useMutation } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { consoleQuery } from '@/service/console'
import { getErrorMessage } from '@/utils/error-message'
import { useManagedWorkspaceMembers } from './use-managed-workspace-members'

type Props = { workspace: ManagedWorkspace; onClose: () => void }

export function WorkspaceTransferDialog({ workspace, onClose }: Props) {
  const { t } = useTranslation(['extend', 'common', 'workspaceMembers'])
  const [page, setPage] = useState(1)
  const [recipient, setRecipient] = useState<string | null>(null)
  const [confirmed, setConfirmed] = useState(false)
  const { roster, params, accountId } = useManagedWorkspaceMembers(workspace.id, page)
  const transfer = useMutation(
    consoleQuery.systemManageExtend.workspaces.byWorkspaceId.transferOwner.post.mutationOptions({
      meta: { errorToast: false },
      onSuccess: onClose,
    }),
  )
  const owner = workspace.owner
  const members = roster.data?.data.filter(
    (member) =>
      member.status === 'active' &&
      member.role !== 'owner' &&
      member.id !== owner?.id &&
      member.id !== accountId,
  )
  const selected = members?.find((member) => member.id === recipient)
  const disabled = transfer.isPending || roster.isPlaceholderData
  const canSubmit = roster.isSuccess && !!owner && !!selected && confirmed && !disabled
  const title = t(($) => $['systemManage.workspaces.transferOwner'])
  const select = (id: string | null) => {
    setRecipient(id)
    setConfirmed(false)
    transfer.reset()
  }
  const changePage = (next: number) => {
    select(null)
    setPage(next)
  }
  return (
    <DialogContent>
      <DialogHeader>
        <DialogTitle>{title}</DialogTitle>
        <DialogDescription>
          <span className="break-all">
            {workspace.name} · {workspace.id}
          </span>
        </DialogDescription>
        <DialogHeaderCloseButton
          disabled={transfer.isPending}
          aria-label={t(($) => $['operation.close'], { ns: 'common' })}
        />
      </DialogHeader>
      <Form
        onFormSubmit={() => {
          if (!canSubmit) return
          transfer.mutate({
            params,
            body: { expected_owner_id: owner.id, new_owner_id: selected.id },
          })
        }}
      >
        <DialogBody className="flex flex-col gap-3">
          <p className="system-sm-medium break-all text-text-primary">
            {t(($) => $['systemManage.workspaces.owner'])} · {owner?.name} ({owner?.email})
          </p>
          {roster.isError ? (
            <div role="alert">
              {t(($) => $['api.actionFailed'], { ns: 'common' })}
              <Button onClick={() => void roster.refetch()}>
                {t(($) => $['operation.retry'], { ns: 'common' })}
              </Button>
            </div>
          ) : (
            <>
              <Field name="new_owner_id">
                <Fieldset
                  render={
                    <RadioGroup<string | null>
                      className="flex-col items-stretch gap-1"
                      disabled={disabled}
                      value={recipient}
                      onValueChange={select}
                    />
                  }
                >
                  <FieldsetLegend className="wrap-anywhere">
                    {t(($) => $['members.transferModal.transferLabel'], { ns: 'workspaceMembers' })}
                  </FieldsetLegend>
                  <div className="h-40 overflow-y-auto" aria-busy={roster.isFetching}>
                    {roster.isPending ? (
                      <p role="status">{t(($) => $.loading, { ns: 'common' })}</p>
                    ) : !members?.length ? (
                      <p>{t(($) => $['systemManage.workspaces.transferEmpty'])}</p>
                    ) : (
                      members.map((member) => (
                        <FieldItem key={member.id}>
                          <FieldLabel className="flex items-center gap-2 py-2">
                            <Radio value={member.id} />
                            <span className="system-sm-regular break-all">
                              {member.name} · {member.email}
                            </span>
                          </FieldLabel>
                        </FieldItem>
                      ))
                    )}
                  </div>
                </Fieldset>
              </Field>
              {roster.data && roster.data.total > roster.data.limit && (
                <div className="flex items-center justify-between gap-2">
                  <Button disabled={disabled || page === 1} onClick={() => changePage(page - 1)}>
                    {t(($) => $['pagination.previous'], { ns: 'common' })}
                  </Button>
                  <span className="system-sm-regular">
                    {roster.data.page} / {Math.ceil(roster.data.total / roster.data.limit)}
                  </span>
                  <Button
                    disabled={disabled || !roster.data.has_more}
                    onClick={() => changePage(page + 1)}
                  >
                    {t(($) => $['pagination.next'], { ns: 'common' })}
                  </Button>
                </div>
              )}
              <p className="system-sm-regular text-text-secondary">
                {t(($) => $['systemManage.workspaces.transferImpact'])}
              </p>
              {owner && selected && (
                <Field name="confirm">
                  <FieldLabel className="flex items-start gap-2 break-all">
                    <Checkbox
                      required
                      checked={confirmed}
                      onCheckedChange={setConfirmed}
                      disabled={disabled}
                    />
                    {t(($) => $['systemManage.workspaces.transferConfirm'], {
                      workspace: workspace.name,
                      from: owner.email,
                      to: selected.email,
                    })}
                  </FieldLabel>
                </Field>
              )}
            </>
          )}
          {transfer.error && (
            <p role="alert" className="system-sm-regular text-text-destructive">
              {getErrorMessage(transfer.error) ?? t(($) => $['api.actionFailed'], { ns: 'common' })}
            </p>
          )}
        </DialogBody>
        <DialogFooter>
          <DialogClose disabled={transfer.isPending} render={<Button />}>
            {t(($) => $['operation.cancel'], { ns: 'common' })}
          </DialogClose>
          <Button
            variant="primary"
            type="submit"
            disabled={!canSubmit}
            loading={transfer.isPending}
          >
            {title}
          </Button>
        </DialogFooter>
      </Form>
    </DialogContent>
  )
}
