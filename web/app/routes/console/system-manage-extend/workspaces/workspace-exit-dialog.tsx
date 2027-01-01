import type { ManagedWorkspaceExitReviewResponse } from '@dify/contracts/api/console/system-manage-extend/types.gen'
import type { ManagedWorkspace } from './page'
import { Button } from '@langgenius/dify-ui/button'
import { Checkbox } from '@langgenius/dify-ui/checkbox'
import { CheckboxGroup } from '@langgenius/dify-ui/checkbox-group'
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
import { Input } from '@langgenius/dify-ui/input'
import { isDefinedError } from '@orpc/client'
import { useMutation, useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useSystemManagementAccess } from '@/features/system-management/access'
import { consoleQuery } from '@/service/console'
import { getErrorMessage } from '@/utils/error-message'

const detail = consoleQuery.systemManageExtend.workspaces.byWorkspaceId

type Props = { workspace: ManagedWorkspace; onClose: () => void }

export function WorkspaceExitDialog({ workspace, onClose }: Props) {
  const { t } = useTranslation(['extend', 'common'])
  const { accountId, workspaceId } = useSystemManagementAccess()
  const operation = detail.exitReview.get
  const input = { params: { workspace_id: workspace.id } }
  const review = useQuery(
    operation.queryOptions({
      input,
      queryKey: [...operation.queryKey({ input }), { accountId, workspaceId }],
      gcTime: 0,
      retry: false,
      meta: { errorToast: false },
    }),
  )
  const data = review.data
  const recovering = !!data?.exit_record && data.exit_record.restored_at === null
  return (
    <DialogContent className="w-152">
      <DialogHeader>
        <DialogTitle>
          {workspace.is_exited
            ? t(($) => $['systemManage.workspaces.exit.recover'])
            : t(($) => $['systemManage.workspaces.exit.title'])}
        </DialogTitle>
        <DialogDescription>
          <span className="break-all">
            {workspace.name} · {workspace.id}
          </span>
        </DialogDescription>
        <DialogHeaderCloseButton aria-label={t(($) => $['operation.close'], { ns: 'common' })} />
      </DialogHeader>
      {review.isPending ? (
        <DialogBody>
          <p role="status" className="h-96">
            {t(($) => $.loading, { ns: 'common' })}
          </p>
        </DialogBody>
      ) : review.isError || !data || data.workspace_id !== workspace.id ? (
        <DialogBody>
          <div role="alert">
            {t(($) => $['api.actionFailed'], { ns: 'common' })}
            <Button onClick={() => void review.refetch()}>
              {t(($) => $['operation.retry'], { ns: 'common' })}
            </Button>
          </div>
        </DialogBody>
      ) : recovering !== workspace.is_exited ? (
        <DialogBody>
          <p role="alert">{t(($) => $['systemManage.workspaces.dialog.conflict'])}</p>
        </DialogBody>
      ) : (
        <ExitConfirmation
          key={data.review_version}
          data={data}
          onClose={onClose}
          refresh={() => void review.refetch()}
        />
      )}
    </DialogContent>
  )
}

function ExitConfirmation({
  data,
  onClose,
  refresh,
}: {
  data: ManagedWorkspaceExitReviewResponse
  onClose: () => void
  refresh: () => void
}) {
  const { t, i18n } = useTranslation([
    'extend',
    'common',
    'permission',
    'navigation',
    'modelProvider',
    'accountSettings',
    'deployments',
  ])
  const [checked, setChecked] = useState<string[]>([])
  const [confirmation, setConfirmation] = useState('')
  const exit = useMutation(
    detail.exit.post.mutationOptions({ meta: { errorToast: false }, onSuccess: onClose }),
  )
  const recover = useMutation(
    detail.recover.post.mutationOptions({ meta: { errorToast: false }, onSuccess: onClose }),
  )
  const record = data.exit_record
  const recovering = !!record && record.restored_at === null
  const mutation = recovering ? recover : exit
  const conflict =
    isDefinedError(mutation.error) && mutation.error.code === 'managed_workspace_status_conflict'
  const required = recovering ? data.recovery_checks : data.manual_checks
  const blocked = data.is_initial || data.status !== 'archive' || data.blockers.length > 0
  const ready =
    !blocked &&
    required.length > 0 &&
    required.every((item) => checked.includes(item)) &&
    confirmation.trim() === data.workspace_id &&
    !mutation.isPending &&
    !conflict
  const blockers = {
    initial_workspace: t(($) => $['systemManage.workspaces.initial']),
    not_archived: t(($) => $['systemManage.workspaces.active']),
    unfinished_workflows: t(($) => $['systemManage.workspaces.exit.unfinished']),
  }
  const manual = {
    backups: t(($) => $['systemManage.workspaces.exit.backups']),
    running_tasks: t(($) => $['systemManage.workspaces.exit.runningTasks']),
    credentials: t(($) => $['group.credential'], { ns: 'permission' }),
    shared_resources: t(($) => $['systemManage.workspaces.exit.sharedResources']),
    identity_bindings: t(($) => $['systemManage.workspaces.exit.identityBindings']),
    storage: t(($) => $['systemManage.workspaces.exit.storage']),
    billing: t(($) => $['group.billing'], { ns: 'permission' }),
    owner_access: t(($) => $['systemManage.workspaces.exit.ownerAccess']),
    scheduled_tasks: t(($) => $['systemManage.workspaces.dialog.schedules']),
    resources: t(($) => $['resourceAccessToken.resources'], { ns: 'accountSettings' }),
  }
  const metrics = {
    member_count: t(($) => $['settings.members'], { ns: 'navigation' }),
    app_count: t(($) => $['group.app'], { ns: 'permission' }),
    agent_count: t(($) => $['group.agent'], { ns: 'permission' }),
    dataset_count: t(($) => $['group.dataset'], { ns: 'permission' }),
    knowledge_fs_count: 'KnowledgeFS',
    api_key_count: t(($) => $['modelProvider.auth.apiKeys'], { ns: 'modelProvider' }),
    scheduled_trigger_count: manual.scheduled_tasks,
    unfinished_workflow_count: blockers.unfinished_workflows,
  }
  const time = new Intl.DateTimeFormat(i18n.language, { dateStyle: 'medium', timeStyle: 'short' })
  return (
    <Form
      onFormSubmit={() => {
        if (!ready) return
        const params = { workspace_id: data.workspace_id }
        const body = {
          review_version: data.review_version,
          confirm_workspace_id: confirmation.trim(),
        }
        if (recovering) recover.mutate({ params, body: { ...body, checks: data.recovery_checks } })
        else exit.mutate({ params, body: { ...body, checks: data.manual_checks } })
      }}
    >
      <DialogBody>
        <div className="flex flex-col gap-3 system-sm-regular wrap-anywhere text-text-secondary">
          <div className="system-sm-medium text-text-primary">
            {t(($) => $['systemManage.workspaces.status'])} ·{' '}
            {recovering
              ? t(($) => $['systemManage.workspaces.exit.exited'])
              : data.status === 'archive'
                ? t(($) => $['systemManage.workspaces.archived'])
                : t(($) => $['systemManage.workspaces.active'])}
          </div>
          {record && (
            <div className="system-xs-regular text-text-secondary">
              {t(($) => $['systemManage.workspaces.exit.exited'])} ·{' '}
              {time.format(new Date(record.exited_at))} ·{' '}
              {t(($) => $['systemManage.workspaces.exit.revoked'])} · {record.revoked_grant_count}
              {record.restored_at && (
                <p>
                  {t(($) => $['systemManage.workspaces.exit.recover'])} ·{' '}
                  {time.format(new Date(record.restored_at))}
                </p>
              )}
            </div>
          )}
          <table className="w-full text-start system-sm-regular">
            <thead>
              <tr className="*:text-start">
                <th>{manual.resources}</th>
                {recovering && <th>{t(($) => $['systemManage.workspaces.exit.exited'])}</th>}
                <th>{t(($) => $['studio.current'], { ns: 'deployments' })}</th>
              </tr>
            </thead>
            <tbody>
              {(Object.keys(metrics) as (keyof typeof metrics)[]).map((key) => (
                <tr key={key} className="border-t border-divider-subtle *:py-1">
                  <td>{metrics[key]}</td>
                  {recovering && <td>{record.baseline[key]}</td>}
                  <td
                    className={
                      recovering && record.baseline[key] !== data[key]
                        ? 'system-sm-semibold text-text-accent'
                        : undefined
                    }
                  >
                    {data[key]}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="border-t border-divider-subtle pt-3">
            <h3 className="system-sm-medium text-text-primary">
              {t(($) => $['systemManage.workspaces.exit.blockers'])} · {data.blockers.length}
            </h3>
            <ul className="mt-2 list-disc ps-4 text-text-destructive">
              {data.blockers.map((reason) => (
                <li key={reason}>{blockers[reason]}</li>
              ))}
            </ul>
          </div>
          <p>{t(($) => $['systemManage.workspaces.exit.hint'])}</p>
          <Field name="checks">
            <Fieldset
              render={
                <CheckboxGroup
                  className="flex-col items-stretch"
                  disabled={blocked || mutation.isPending}
                  value={checked}
                  onValueChange={setChecked}
                />
              }
            >
              <FieldsetLegend>{t(($) => $['systemManage.workspaces.exit.manual'])}</FieldsetLegend>
              <div className="grid grid-cols-2 gap-2">
                {required.map((task) => (
                  <FieldItem key={task}>
                    <FieldLabel className="flex items-center gap-2">
                      <Checkbox value={task} />
                      {manual[task]}
                    </FieldLabel>
                  </FieldItem>
                ))}
              </div>
            </Fieldset>
          </Field>
          {!blocked && (
            <Field name="confirm_workspace_id">
              <FieldLabel>{t(($) => $['systemManage.workspaces.exit.confirm'])}</FieldLabel>
              <Input
                autoComplete="off"
                value={confirmation}
                onValueChange={setConfirmation}
                readOnly={mutation.isPending}
                required
              />
            </Field>
          )}
          {mutation.error && (
            <div role="alert" className="text-text-destructive">
              {conflict ? (
                <>
                  {t(($) => $['systemManage.workspaces.dialog.conflict'])}
                  <Button onClick={refresh}>
                    {t(($) => $['operation.retry'], { ns: 'common' })}
                  </Button>
                </>
              ) : (
                (getErrorMessage(mutation.error) ??
                t(($) => $['api.actionFailed'], { ns: 'common' }))
              )}
            </div>
          )}
        </div>
      </DialogBody>
      <DialogFooter>
        <DialogClose disabled={mutation.isPending} render={<Button />}>
          {t(($) => $['operation.cancel'], { ns: 'common' })}
        </DialogClose>
        {!blocked && (
          <Button
            type="submit"
            tone={recovering ? 'default' : 'destructive'}
            variant="primary"
            disabled={!ready}
            loading={mutation.isPending}
          >
            {recovering
              ? t(($) => $['systemManage.workspaces.exit.recover'])
              : t(($) => $['systemManage.workspaces.exit.submit'])}
          </Button>
        )}
      </DialogFooter>
    </Form>
  )
}
