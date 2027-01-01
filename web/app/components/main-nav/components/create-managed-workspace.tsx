import { Button } from '@langgenius/dify-ui/button'
import { Field, FieldDescription, FieldError, FieldLabel } from '@langgenius/dify-ui/field'
import { Form } from '@langgenius/dify-ui/form'
import { Input } from '@langgenius/dify-ui/input'
import { isDefinedError } from '@orpc/client'
import { useMutation } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { v4 as uuid4 } from 'uuid'
import { useSystemManagementAccess } from '@/features/system-management/access'
import { consoleQuery } from '@/service/console'
import { getErrorMessage } from '@/utils/error-message'
import { WorkspaceMenuItemContent } from './workspace-menu-content'

export function CreateManagedWorkspace() {
  const { canManageSystem } = useSystemManagementAccess()
  const [editing, setEditing] = useState(false)
  const { t } = useTranslation(['common'])
  if (!canManageSystem) return null
  if (editing) return <WorkspaceForm onClose={() => setEditing(false)} />
  return (
    <button
      type="button"
      className="flex h-9 w-full items-center gap-2 px-4 text-start hover:bg-state-base-hover focus-visible:-outline-offset-2"
      onClick={() => setEditing(true)}
    >
      <WorkspaceMenuItemContent
        icon={<span aria-hidden className="i-ri-add-line size-4" />}
        label={t(($) => $['workspace.create.title'])}
      />
    </button>
  )
}

export function WorkspaceForm({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation(['common'])
  const [requestId] = useState(() => uuid4())
  const create = useMutation(
    consoleQuery.systemManageExtend.workspaces.post.mutationOptions({
      meta: { errorToast: false },
      onSuccess: onClose,
    }),
  )
  const ownerUnavailable =
    isDefinedError(create.error) && create.error.code === 'managed_workspace_owner_unavailable'
  return (
    <Form<{ name: string; owner_email: string }>
      className="flex flex-col gap-2 p-3"
      errors={
        ownerUnavailable
          ? { owner_email: t(($) => $['workspace.create.ownerUnavailable']) }
          : undefined
      }
      onFormSubmit={({ name, owner_email }) => {
        if (create.isPending || create.isSuccess) return
        const ownerEmail = owner_email.trim()
        create.mutate({
          body: {
            name: name.trim(),
            request_id: requestId,
            ...(ownerEmail && { owner_email: ownerEmail }),
          },
        })
      }}
    >
      <Field
        name="name"
        validate={(value) =>
          typeof value === 'string' && value.trim()
            ? undefined
            : t(($) => $['workspace.create.nameRequired'])
        }
      >
        <FieldLabel>{t(($) => $['workspace.create.name'])}</FieldLabel>
        <Input required maxLength={255} readOnly={create.isPending} autoComplete="off" />
        <FieldError>{t(($) => $['workspace.create.nameRequired'])}</FieldError>
      </Field>
      <Field name="owner_email">
        <FieldLabel>{t(($) => $['workspace.create.ownerEmail'])}</FieldLabel>
        <Input type="email" maxLength={255} readOnly={create.isPending} autoComplete="off" />
        <FieldDescription>{t(($) => $['workspace.create.ownerHint'])}</FieldDescription>
        <FieldError />
      </Field>
      {create.error && !ownerUnavailable && (
        <p role="alert" className="system-sm-regular text-text-destructive">
          {getErrorMessage(create.error) ?? t(($) => $['api.actionFailed'])}
        </p>
      )}
      <div className="flex justify-end gap-2">
        <Button type="button" disabled={create.isPending} onClick={onClose}>
          {t(($) => $['operation.cancel'])}
        </Button>
        <Button type="submit" variant="primary" loading={create.isPending}>
          {t(($) => $['operation.create'])}
        </Button>
      </div>
    </Form>
  )
}
