import type { ManagedMemberRole } from '@dify/contracts/api/console/system-manage-extend/types.gen'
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
import { Field, FieldError, FieldLabel } from '@langgenius/dify-ui/field'
import { Form } from '@langgenius/dify-ui/form'
import { Input } from '@langgenius/dify-ui/input'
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
import { isDefinedError } from '@orpc/client'
import { useMutation, useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useSystemManagementAccess } from '@/features/system-management/access'
import { consoleQuery } from '@/service/console'
import { getErrorMessage } from '@/utils/error-message'
import { useManagedWorkspaceMembers } from './use-managed-workspace-members'

type Props = {
  workspace: ManagedWorkspace
  action: 'edit' | 'members' | 'add'
  onClose: () => void
}

const detail = consoleQuery.systemManageExtend.workspaces.byWorkspaceId

export function WorkspaceActionDialog({ workspace, action, onClose }: Props) {
  const { t } = useTranslation(['extend', 'common'])
  const title =
    action === 'edit'
      ? t(($) => $['operation.edit'], { ns: 'common' })
      : action === 'members'
        ? t(($) => $['systemManage.workspaces.members'])
        : t(($) => $['systemManage.workspaces.add'])
  return (
    <DialogContent>
      <DialogHeader>
        <DialogTitle>{title}</DialogTitle>
        <DialogDescription>
          <span className="break-all">
            {workspace.name} · {workspace.id}
          </span>
        </DialogDescription>
        <DialogHeaderCloseButton aria-label={t(($) => $['operation.close'], { ns: 'common' })} />
      </DialogHeader>
      {action === 'edit' ? (
        <WorkspaceEditor workspace={workspace} onClose={onClose} />
      ) : (
        <Members workspace={workspace} action={action} onClose={onClose} />
      )}
    </DialogContent>
  )
}

function Submit({
  pending,
  error,
  disabled,
}: {
  pending: boolean
  error: string | undefined
  disabled?: boolean
}) {
  const { t } = useTranslation(['common'])
  return (
    <>
      {error != null && (
        <p className="px-6 system-sm-regular text-text-destructive" role="alert">
          {error}
        </p>
      )}
      <DialogFooter>
        <DialogClose disabled={pending} render={<Button type="button" />}>
          {t(($) => $['operation.cancel'])}
        </DialogClose>
        <Button type="submit" variant="primary" disabled={disabled} loading={pending}>
          {t(($) => $['operation.save'])}
        </Button>
      </DialogFooter>
    </>
  )
}

function WorkspaceEditor({ workspace, onClose }: Omit<Props, 'action'>) {
  const { t } = useTranslation(['common', 'extend', 'navigation', 'permission', 'modelProvider'])
  const current = workspace.status
  const [status, setStatus] = useState(current)
  const [confirmed, setConfirmed] = useState(false)
  const [invite, setInvite] = useState(workspace.allow_member_invite)
  const [transfer, setTransfer] = useState(workspace.allow_owner_transfer)
  const policyChanged =
    invite !== workspace.allow_member_invite || transfer !== workspace.allow_owner_transfer
  const statusChanged = status !== current
  const { accountId, workspaceId } = useSystemManagementAccess()
  const impactRead = detail.impact.get
  const input = { params: { workspace_id: workspace.id } }
  const impact = useQuery(
    impactRead.queryOptions({
      input,
      queryKey: [...impactRead.queryKey({ input }), { accountId, workspaceId }],
      enabled: statusChanged,
      retry: false,
      gcTime: 0,
      meta: { errorToast: false },
    }),
  )
  const blocked = statusChanged && (!confirmed || !impact.isSuccess)
  const choices = [
    { value: 'normal', label: t(($) => $['systemManage.workspaces.active'], { ns: 'extend' }) },
    { value: 'archive', label: t(($) => $['systemManage.workspaces.archived'], { ns: 'extend' }) },
  ] as const
  const update = useMutation(
    detail.patch.mutationOptions({ meta: { errorToast: false }, onSuccess: onClose }),
  )
  return (
    <Form<{ name: string }>
      onFormSubmit={({ name }) => {
        if (update.isPending || blocked) return
        const trimmed = name.trim()
        const body = {
          ...(trimmed !== workspace.name && { name: trimmed }),
          ...(statusChanged && { expected_status: current, status }),
          ...(policyChanged && { allow_member_invite: invite, allow_owner_transfer: transfer }),
        }
        if (Object.keys(body).length === 0) {
          onClose()
          return
        }
        update.mutate({ params: { workspace_id: workspace.id }, body })
      }}
    >
      <DialogBody className="flex flex-col gap-4">
        <Field
          name="name"
          validate={(value) =>
            typeof value === 'string' && value.trim()
              ? undefined
              : t(($) => $['workspace.create.nameRequired'])
          }
        >
          <FieldLabel>{t(($) => $['workspace.create.name'])}</FieldLabel>
          <Input
            required
            maxLength={255}
            defaultValue={workspace.name}
            readOnly={update.isPending}
          />
          <FieldError>{t(($) => $['workspace.create.nameRequired'])}</FieldError>
        </Field>
        {!workspace.is_initial && (
          <Field name="status">
            <Select<ManagedWorkspace['status']>
              items={choices}
              value={status}
              disabled={update.isPending}
              onValueChange={(value) => {
                if (value) setStatus(value)
                setConfirmed(false)
              }}
            >
              <SelectLabel>
                {t(($) => $['systemManage.workspaces.status'], { ns: 'extend' })}
              </SelectLabel>
              <SelectTrigger>
                <SelectValue />
                <SelectIcon />
              </SelectTrigger>
              <SelectPortal>
                <SelectPositioner>
                  <SelectPopup>
                    <SelectList>
                      {choices.map(({ value, label }) => (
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
          </Field>
        )}
        {!workspace.is_initial && (
          <div className="flex flex-col gap-2">
            <Field name="allow_member_invite">
              <FieldLabel className="flex items-center gap-2">
                <Checkbox
                  checked={invite}
                  onCheckedChange={setInvite}
                  disabled={update.isPending}
                />
                {t(($) => $['systemManage.workspaces.dialog.allowMemberInvite'], { ns: 'extend' })}
              </FieldLabel>
              {!invite && (
                <p className="system-xs-regular text-text-tertiary">
                  {t(($) => $['systemManage.workspaces.dialog.policyHint'], { ns: 'extend' })}
                </p>
              )}
            </Field>
            <Field name="allow_owner_transfer">
              <FieldLabel className="flex items-center gap-2">
                <Checkbox
                  checked={transfer}
                  onCheckedChange={setTransfer}
                  disabled={update.isPending}
                />
                {t(($) => $['systemManage.workspaces.dialog.allowOwnerTransfer'], { ns: 'extend' })}
              </FieldLabel>
            </Field>
          </div>
        )}
        {statusChanged && (
          <Field name="confirm">
            <p className="system-sm-regular text-text-secondary">
              {t(($) => $['systemManage.workspaces.dialog.archiveHint'], { ns: 'extend' })}
            </p>
            <div className="min-h-12 py-2 system-xs-regular text-text-secondary">
              {impact.isError ? (
                <Button type="button" onClick={() => void impact.refetch()}>
                  {t(($) => $['operation.retry'])}
                </Button>
              ) : impact.data ? (
                <div className="grid grid-cols-2 gap-2">
                  <span>
                    {t(($) => $['settings.members'], { ns: 'navigation' })} ·{' '}
                    {workspace.member_count}
                  </span>
                  <span>
                    {t(($) => $['group.app'], { ns: 'permission' })} · {impact.data.app_count}
                  </span>
                  <span>
                    {t(($) => $['systemManage.workspaces.dialog.schedules'], { ns: 'extend' })} ·{' '}
                    {impact.data.scheduled_trigger_count}
                  </span>
                  <span>
                    {t(($) => $['modelProvider.auth.apiKeys'], { ns: 'modelProvider' })} ·{' '}
                    {impact.data.api_key_count}
                  </span>
                </div>
              ) : (
                <span role="status">{t(($) => $.loading)}</span>
              )}
            </div>
            <FieldLabel className="flex items-center gap-2">
              <Checkbox
                checked={confirmed}
                onCheckedChange={setConfirmed}
                required
                disabled={update.isPending || !impact.isSuccess}
              />
              {t(($) => $['systemManage.workspaces.dialog.confirmStatus'], { ns: 'extend' })}
            </FieldLabel>
          </Field>
        )}
      </DialogBody>
      <Submit
        pending={update.isPending}
        disabled={blocked}
        error={
          isDefinedError(update.error) && update.error.code === 'managed_workspace_status_conflict'
            ? t(($) => $['systemManage.workspaces.dialog.conflict'], { ns: 'extend' })
            : update.error
              ? (getErrorMessage(update.error) ?? t(($) => $['api.actionFailed']))
              : undefined
        }
      />
    </Form>
  )
}

function Members({ workspace, action, onClose }: Props) {
  const { t } = useTranslation(['common', 'accountSettings', 'workspaceMembers'])
  const [page, setPage] = useState(1)
  const { roster, params } = useManagedWorkspaceMembers(
    workspace.id,
    page,
    action === 'add' ? 1 : 10,
  )
  const add = useMutation(
    detail.members.post.mutationOptions({ meta: { errorToast: false }, onSuccess: onClose }),
  )
  const roles: Record<ManagedMemberRole | 'owner', string> = {
    owner: t(($) => $['personalAccessToken.roleOwner'], { ns: 'accountSettings' }),
    admin: t(($) => $['personalAccessToken.roleAdmin'], { ns: 'accountSettings' }),
    editor: t(($) => $['personalAccessToken.roleEditor'], { ns: 'accountSettings' }),
    normal: t(($) => $['personalAccessToken.roleMember'], { ns: 'accountSettings' }),
    dataset_operator: t(($) => $['personalAccessToken.roleDatasetOperator'], {
      ns: 'accountSettings',
    }),
  }
  const { data } = roster
  if (roster.isError)
    return (
      <DialogBody>
        <p role="alert">{t(($) => $['api.actionFailed'])}</p>
        <Button onClick={() => void roster.refetch()}>{t(($) => $['operation.retry'])}</Button>
      </DialogBody>
    )
  if (!data)
    return (
      <DialogBody>
        <p className={action === 'add' ? 'h-52' : 'h-96'} role="status">
          {t(($) => $.loading)}
        </p>
      </DialogBody>
    )
  if (action === 'add') {
    const items = data.assignable_roles.map((value) => ({ value, label: roles[value] }))
    if (!items.length)
      return (
        <DialogBody>
          <p role="alert">{t(($) => $['members.invalidRole'], { ns: 'workspaceMembers' })}</p>
        </DialogBody>
      )
    return (
      <Form<{ email: string; role: ManagedMemberRole }>
        onFormSubmit={({ email, role }) => {
          if (!add.isPending) add.mutate({ params, body: { email: email.trim(), role } })
        }}
      >
        <DialogBody className="flex flex-col gap-4">
          <Field name="email">
            <FieldLabel>{t(($) => $['account.email'], { ns: 'accountSettings' })}</FieldLabel>
            <Input type="email" required autoComplete="off" readOnly={add.isPending} />
            <FieldError>
              {t(($) => $['members.emailInvalid'], { ns: 'workspaceMembers' })}
            </FieldError>
          </Field>
          <Field name="role">
            <Select<ManagedMemberRole>
              name="role"
              items={items}
              required
              defaultValue="normal"
              disabled={add.isPending}
            >
              <SelectLabel>{t(($) => $['members.role'], { ns: 'workspaceMembers' })}</SelectLabel>
              <SelectTrigger>
                <SelectValue />
                <SelectIcon />
              </SelectTrigger>
              <SelectPortal>
                <SelectPositioner>
                  <SelectPopup>
                    <SelectList>
                      {items.map(({ value, label }) => (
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
          </Field>
        </DialogBody>
        <Submit
          pending={add.isPending}
          error={
            add.error ? (getErrorMessage(add.error) ?? t(($) => $['api.actionFailed'])) : undefined
          }
        />
      </Form>
    )
  }
  return (
    <>
      <DialogBody>
        <div className="h-96" aria-busy={roster.isPlaceholderData}>
          {!data.data.length && t(($) => $.noData)}
          <ul className="divide-y divide-divider-subtle">
            {data.data.map((member) => (
              <li className="flex items-center justify-between gap-4 py-2" key={member.id}>
                <div className="min-w-0 system-sm-medium break-all text-text-primary">
                  {member.name}
                  <div className="system-xs-regular text-text-tertiary">{member.email}</div>
                </div>
                <span className="shrink-0 system-xs-medium text-text-secondary">
                  {Object.entries(roles).find(([role]) => role === member.role)?.[1] ?? member.role}
                </span>
              </li>
            ))}
          </ul>
        </div>
      </DialogBody>
      <DialogFooter>
        <Button disabled={page === 1 || roster.isPlaceholderData} onClick={() => setPage(page - 1)}>
          {t(($) => $['pagination.previous'])}
        </Button>
        <span className="self-center system-sm-regular">
          {data.page} / {Math.max(1, Math.ceil(data.total / data.limit))}
        </span>
        <Button
          disabled={!data.has_more || roster.isPlaceholderData}
          onClick={() => setPage(page + 1)}
        >
          {t(($) => $['pagination.next'])}
        </Button>
      </DialogFooter>
    </>
  )
}
