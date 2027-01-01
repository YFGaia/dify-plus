import type { ManagedWorkspace } from './page'
import type { consoleClient } from '@/service/console'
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
import {
  Field,
  FieldDescription,
  FieldError,
  FieldItem,
  FieldLabel,
} from '@langgenius/dify-ui/field'
import { Fieldset, FieldsetLegend } from '@langgenius/dify-ui/fieldset'
import { Form } from '@langgenius/dify-ui/form'
import { Radio, RadioGroup } from '@langgenius/dify-ui/radio-group'
import { Textarea } from '@langgenius/dify-ui/textarea'
import { isDefinedError } from '@orpc/client'
import { useMutation, useQuery, useSuspenseQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { PermissionType } from '@/app/components/plugins/types'
import { systemFeaturesQueryOptions } from '@/features/system-features/client'
import { useSystemManagementAccess } from '@/features/system-management/access'
import { consoleQuery } from '@/service/console'
import { getErrorMessage } from '@/utils/error-message'
import { formatFileSize } from '@/utils/format'

type Props = { workspace: ManagedWorkspace; onClose: () => void }
type Resources = Awaited<
  ReturnType<typeof consoleClient.systemManageExtend.workspaces.byWorkspaceId.resources.get>
>
const resources = consoleQuery.systemManageExtend.workspaces.byWorkspaceId.resources

function pluginIds(value: string) {
  return value
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)
    .sort()
}

export function WorkspaceResourcesDialog({ workspace, onClose }: Props) {
  const { t } = useTranslation(['extend', 'common'])
  const { accountId, workspaceId } = useSystemManagementAccess()
  const input = { params: { workspace_id: workspace.id } }
  const result = useQuery(
    resources.get.queryOptions({
      input,
      queryKey: [...resources.get.queryKey({ input }), { accountId, workspaceId }],
      retry: false,
      gcTime: 0,
      meta: { errorToast: false },
    }),
  )
  return (
    <DialogContent>
      <DialogHeader>
        <DialogTitle>{t(($) => $['systemManage.workspaces.resources.title'])}</DialogTitle>
        <DialogDescription>
          <span className="break-all">
            {workspace.name} · {workspace.id}
          </span>
        </DialogDescription>
        <DialogHeaderCloseButton aria-label={t(($) => $['operation.close'], { ns: 'common' })} />
      </DialogHeader>
      {result.isError ? (
        <DialogBody>
          <p role="alert">{t(($) => $['api.actionFailed'], { ns: 'common' })}</p>
          <Button onClick={() => void result.refetch()}>
            {t(($) => $['operation.retry'], { ns: 'common' })}
          </Button>
        </DialogBody>
      ) : result.isPending ? (
        <DialogBody>
          <p role="status" className="h-80">
            {t(($) => $.loading, { ns: 'common' })}
          </p>
        </DialogBody>
      ) : (
        <ResourceSettings workspace={workspace} data={result.data} onClose={onClose} />
      )}
    </DialogContent>
  )
}

function ResourceSettings({ workspace, data, onClose }: Props & { data: Resources }) {
  const { t } = useTranslation(['extend', 'common', 'plugin'])
  const { data: features } = useSuspenseQuery(systemFeaturesQueryOptions())
  const [expected] = useState(data.install_permission)
  const [permission, setPermission] = useState(expected)
  const [original] = useState(data.plugin_allowlist)
  const [restricted, setRestricted] = useState(original !== null)
  const [draft, setDraft] = useState(original?.join('\n') ?? '')
  const allowlist = restricted ? pluginIds(draft) : null
  const update = useMutation(
    resources.put.mutationOptions({ meta: { errorToast: false }, onSuccess: onClose }),
  )
  const editable = data.can_edit && workspace.status === 'normal' && !features.rbac_enabled
  const conflict =
    isDefinedError(update.error) && update.error.code === 'workspace_plugin_policy_conflict'
  const listChanged = allowlist?.join('\n') !== original?.join('\n')
  const canSave =
    editable && (permission !== expected || listChanged) && !update.isPending && !conflict
  const metrics = [
    [t(($) => $['systemManage.workspaces.resources.files']), data.file_count],
    [
      t(($) => $['systemManage.workspaces.resources.bytes']),
      data.file_bytes >= 1024
        ? `${data.file_bytes} (${formatFileSize(data.file_bytes)})`
        : data.file_bytes,
    ],
    [t(($) => $['systemManage.workspaces.resources.providers']), data.provider_credentials],
    [t(($) => $['systemManage.workspaces.resources.models']), data.model_credentials],
    [t(($) => $['systemManage.workspaces.resources.tools']), data.tool_credentials],
  ] as const
  return (
    <Form
      className="contents"
      onFormSubmit={() => {
        if (!canSave) return
        update.mutate({
          params: { workspace_id: workspace.id },
          body: {
            install_permission: permission,
            expected_install_permission: expected,
            ...(listChanged && {
              plugin_allowlist: allowlist,
              expected_plugin_allowlist: original,
            }),
          },
        })
      }}
    >
      <DialogBody className="flex flex-col gap-4">
        <dl className="flex flex-col gap-2 rounded-xl bg-background-section p-3 system-sm-regular text-text-secondary">
          {metrics.map(([label, value]) => (
            <div key={label} className="flex flex-wrap justify-between gap-1">
              <dt>{label}</dt>
              <dd className="system-sm-semibold text-text-primary tabular-nums">{value}</dd>
            </div>
          ))}
        </dl>
        <Field name="install_permission">
          <Fieldset
            render={
              <RadioGroup<PermissionType>
                value={permission}
                disabled={!editable || update.isPending}
                onValueChange={(value) => {
                  if (value) setPermission(value)
                }}
                className="flex-col items-stretch gap-2"
              />
            }
          >
            <FieldsetLegend>
              {t(($) => $['privilege.quickWhoCanInstall'], { ns: 'plugin' })}
            </FieldsetLegend>
            {Object.values(PermissionType).map((option) => (
              <FieldItem key={option}>
                <FieldLabel className="flex items-center gap-2">
                  <Radio value={option} />
                  {t(($) => $[`privilege.${option}`], { ns: 'plugin' })}
                </FieldLabel>
              </FieldItem>
            ))}
          </Fieldset>
        </Field>
        <p className="system-sm-regular text-text-secondary">
          {features.rbac_enabled
            ? t(($) => $['systemManage.workspaces.resources.rbac'])
            : workspace.status === 'archive'
              ? t(($) => $['systemManage.workspaces.archived'])
              : editable
                ? t(($) => $['systemManage.workspaces.resources.hint'])
                : t(($) => $['systemManage.common.noPermission'])}
        </p>
        <Field name="restrict_plugins">
          <FieldLabel className="flex items-center gap-2">
            <Checkbox
              checked={restricted}
              onCheckedChange={setRestricted}
              disabled={!editable || update.isPending || conflict}
            />
            {t(($) => $['systemManage.workspaces.resources.allowlist'])}
          </FieldLabel>
        </Field>
        {restricted && (
          <Field
            name="plugin_allowlist"
            validate={(value) => {
              const ids = pluginIds(String(value))
              return ids.length <= 500 &&
                new Set(ids).size === ids.length &&
                ids.every((id) => id.length <= 255 && /^[\w-]+\/[\w-]+$/.test(id))
                ? undefined
                : t(($) => $['systemManage.workspaces.resources.invalidList'])
            }}
          >
            <FieldLabel>{t(($) => $['marketplace.home.plugins'], { ns: 'plugin' })}</FieldLabel>
            <Textarea
              value={draft}
              onValueChange={setDraft}
              rows={4}
              readOnly={!editable || update.isPending || conflict}
              spellCheck={false}
            />
            <FieldDescription>
              {t(($) => $['systemManage.workspaces.resources.listHint'])}
            </FieldDescription>
            <FieldError />
          </Field>
        )}
        {update.error && (
          <p role="alert" className="system-sm-regular text-text-destructive">
            {conflict
              ? t(($) => $['systemManage.workspaces.dialog.conflict'])
              : (getErrorMessage(update.error) ??
                t(($) => $['api.actionFailed'], { ns: 'common' }))}
          </p>
        )}
      </DialogBody>
      <DialogFooter>
        <DialogClose render={<Button type="button" />}>
          {t(($) => $['operation.close'], { ns: 'common' })}
        </DialogClose>
        {editable && (
          <Button type="submit" variant="primary" disabled={!canSave} loading={update.isPending}>
            {t(($) => $['operation.save'], { ns: 'common' })}
          </Button>
        )}
      </DialogFooter>
    </Form>
  )
}
