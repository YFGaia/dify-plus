import { Button } from '@langgenius/dify-ui/button'
import { Field, FieldError, FieldLabel } from '@langgenius/dify-ui/field'
import { Form } from '@langgenius/dify-ui/form'
import { Input } from '@langgenius/dify-ui/input'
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

function WorkspaceForm({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation(['common'])
  const [requestId] = useState(() => uuid4())
  const create = useMutation(
    consoleQuery.systemManageExtend.workspaces.post.mutationOptions({
      meta: { errorToast: false },
      onSuccess: onClose,
    }),
  )
  return (
    <Form<{ name: string }>
      className="flex flex-col gap-2 p-3"
      onFormSubmit={({ name }) => {
        if (!create.isPending && !create.isSuccess)
          create.mutate({ body: { name: name.trim(), request_id: requestId } })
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
      {create.error && (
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
