import type { ManagedWorkspace } from './page'
import { Button } from '@langgenius/dify-ui/button'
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
import { isDefinedError } from '@orpc/client'
import { useMutation, useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useSystemManagementAccess } from '@/features/system-management/access'
import { consoleQuery } from '@/service/console'
import { getErrorMessage } from '@/utils/error-message'

type Props = { workspace: ManagedWorkspace; onClose: () => void }
const grants = consoleQuery.systemManageExtend.workspaces.byWorkspaceId.credentialGrants

export function WorkspaceCredentialsDialog({ workspace, onClose }: Props) {
  const { t } = useTranslation([
    'extend',
    'common',
    'tools',
    'billing',
    'permission',
    'plugin',
    'navigation',
  ])
  const { accountId, workspaceId } = useSystemManagementAccess()
  const params = { workspace_id: workspace.id }
  const input = { params }
  const [choice, setChoice] = useState<string | null>(null)
  const result = useQuery(
    grants.get.queryOptions({
      input,
      queryKey: [...grants.get.queryKey({ input }), { accountId, workspaceId }],
      retry: false,
      gcTime: 0,
      meta: { errorToast: false },
    }),
  )
  const grant = useMutation(
    grants.post.mutationOptions({ meta: { errorToast: false }, onSuccess: onClose }),
  )
  const revoke = useMutation(
    grants.byGrantId.delete.mutationOptions({ meta: { errorToast: false }, onSuccess: onClose }),
  )
  const pending = grant.isPending || revoke.isPending
  const error = grant.error ?? revoke.error
  const conflict =
    (isDefinedError(grant.error) && grant.error.code === 'workspace_credential_conflict') ||
    (isDefinedError(revoke.error) && revoke.error.code === 'workspace_credential_conflict')
  const data =
    result.data?.workspace_id === workspace.id &&
    result.data.source_workspace_id === workspaceId &&
    !result.isError
      ? result.data
      : undefined
  // A changed grant must be selected again before the administrator can revoke it.
  const entries = data?.credentials.map((item) => ({
    item,
    key: `${item.kind}:${item.credential_id}:${item.grant_id ?? ''}`,
    enabled:
      item.grant_id !== null || (data.can_grant && item.available && workspace.status === 'normal'),
  }))
  const selected = entries?.find((entry) => entry.key === choice && entry.enabled)?.item
  const types = {
    provider: t(($) => $['settings.provider'], { ns: 'navigation' }),
    model: t(($) => $['categorySingle.model'], { ns: 'plugin' }),
    tool: t(($) => $['categorySingle.tool'], { ns: 'plugin' }),
  }
  return (
    <DialogContent>
      <DialogHeader>
        <DialogTitle>{t(($) => $['systemManage.workspaces.credentials.title'])}</DialogTitle>
        <DialogDescription>
          <span className="break-all">
            {workspace.name} · {workspace.id}
          </span>
        </DialogDescription>
        <DialogHeaderCloseButton aria-label={t(($) => $['operation.close'], { ns: 'common' })} />
      </DialogHeader>
      <Form
        className="contents"
        onFormSubmit={() => {
          if (!selected || pending || conflict) return
          if (selected.grant_id !== null)
            revoke.mutate({ params: { ...params, grant_id: selected.grant_id } })
          else
            grant.mutate({
              params,
              body: { kind: selected.kind, credential_id: selected.credential_id },
            })
        }}
      >
        <DialogBody className="flex flex-col gap-4">
          <p className="system-sm-regular text-text-secondary">
            {t(($) => $['systemManage.workspaces.credentials.hint'])}
          </p>
          <p className="system-sm-regular text-text-secondary">
            {t(($) => $['systemManage.workspaces.credentials.requirements'])}
          </p>
          {result.isPending ? (
            <p className="h-64" role="status">
              {t(($) => $.loading, { ns: 'common' })}
            </p>
          ) : !entries ? (
            <div role="alert">
              {t(($) => $['api.actionFailed'], { ns: 'common' })}
              <Button type="button" onClick={() => void result.refetch()}>
                {t(($) => $['operation.retry'], { ns: 'common' })}
              </Button>
            </div>
          ) : entries.length === 0 ? (
            <p>{t(($) => $.noData, { ns: 'common' })}</p>
          ) : (
            <Field name="credential">
              <Fieldset
                render={
                  <RadioGroup<string | null>
                    className="flex-col items-stretch gap-2"
                    disabled={pending || conflict}
                    value={choice}
                    onValueChange={(value) => {
                      setChoice(value)
                      grant.reset()
                      revoke.reset()
                    }}
                  />
                }
              >
                <FieldsetLegend>
                  {t(($) => $['group.credential'], { ns: 'permission' })}
                </FieldsetLegend>
                <div className="max-h-72 overflow-y-auto">
                  {entries.map(({ item, key, enabled }) => (
                    <FieldItem key={key}>
                      <FieldLabel className="flex items-center gap-2 py-2">
                        <Radio value={key} disabled={!enabled} />
                        <span className="min-w-0 wrap-anywhere">
                          <span className="block system-sm-medium">
                            {item.name || item.grant_id}
                          </span>
                          <span className="block system-xs-regular text-text-secondary">
                            {[types[item.kind], item.provider, item.model]
                              .filter(Boolean)
                              .join(' · ')}
                          </span>
                          {item.grant_id && (
                            <span className="block system-xs-medium">
                              {t(($) => $['auth.authorized'], { ns: 'tools' })}
                            </span>
                          )}
                          {!item.available && (
                            <span className="block system-xs-medium text-text-warning">
                              {t(($) => $['plansCommon.unavailable'], { ns: 'billing' })}
                            </span>
                          )}
                        </span>
                      </FieldLabel>
                    </FieldItem>
                  ))}
                </div>
              </Fieldset>
            </Field>
          )}
          {error && (
            <p role="alert" className="system-sm-regular text-text-destructive">
              {conflict
                ? t(($) => $['systemManage.workspaces.dialog.conflict'])
                : (getErrorMessage(error) ?? t(($) => $['api.actionFailed'], { ns: 'common' }))}
            </p>
          )}
        </DialogBody>
        <DialogFooter>
          <DialogClose render={<Button type="button" />}>
            {t(($) => $['operation.close'], { ns: 'common' })}
          </DialogClose>
          <Button
            type="submit"
            variant="primary"
            tone={selected?.grant_id ? 'destructive' : 'default'}
            loading={pending}
            disabled={!selected || pending || conflict}
          >
            {selected?.grant_id
              ? t(($) => $['systemManage.workspaces.credentials.revoke'])
              : t(($) => $['mcp.authorize'], { ns: 'tools' })}
          </Button>
        </DialogFooter>
      </Form>
    </DialogContent>
  )
}
