import type { ManagedWorkspace } from './page'
import type { consoleClient } from '@/service/console'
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
import { Field, FieldDescription, FieldError, FieldLabel } from '@langgenius/dify-ui/field'
import { Form } from '@langgenius/dify-ui/form'
import { Input } from '@langgenius/dify-ui/input'
import { isDefinedError } from '@orpc/client'
import { useMutation, useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useSystemManagementAccess } from '@/features/system-management/access'
import { consoleQuery } from '@/service/console'
import { keepPreviousDataForKey } from '@/service/query-placeholder'
import { getErrorMessage } from '@/utils/error-message'

type Props = { workspace: ManagedWorkspace; onClose: () => void }
type Report = Awaited<
  ReturnType<typeof consoleClient.systemManageExtend.workspaces.byWorkspaceId.budget.get>
>
const budget = consoleQuery.systemManageExtend.workspaces.byWorkspaceId.budget

function shiftMonth(month: string, delta: number) {
  const date = new Date(`${month}-01T00:00:00Z`)
  date.setUTCMonth(date.getUTCMonth() + delta)
  return date.toISOString().slice(0, 7)
}

export function WorkspaceBudgetDialog({ workspace, onClose }: Props) {
  const { t } = useTranslation(['extend', 'common'])
  const [month, setMonth] = useState<string>()
  const { accountId, workspaceId } = useSystemManagementAccess()
  const params = { workspace_id: workspace.id }
  const input = { params, query: month ? { month } : {} }
  const report = useQuery(
    budget.get.queryOptions({
      input,
      queryKey: [...budget.get.queryKey({ input }), { accountId, workspaceId }],
      placeholderData: keepPreviousDataForKey([
        ...budget.get.key({ input: { params } }),
        { accountId, workspaceId },
      ]),
      gcTime: 0,
      retry: false,
      meta: { errorToast: false },
    }),
  )

  return (
    <DialogContent>
      <DialogHeader>
        <DialogTitle>{t(($) => $['systemManage.workspaces.budget.title'])}</DialogTitle>
        <DialogDescription>
          <span className="break-all">
            {workspace.name} · {workspace.id}
          </span>
        </DialogDescription>
        <DialogHeaderCloseButton aria-label={t(($) => $['operation.close'], { ns: 'common' })} />
      </DialogHeader>
      {report.isError ? (
        <DialogBody>
          <p role="alert">{t(($) => $['api.actionFailed'], { ns: 'common' })}</p>
          <Button onClick={() => void report.refetch()}>
            {t(($) => $['operation.retry'], { ns: 'common' })}
          </Button>
        </DialogBody>
      ) : report.isPending ? (
        <DialogBody>
          <p className="h-120" role="status">
            {t(($) => $.loading, { ns: 'common' })}
          </p>
        </DialogBody>
      ) : (
        <BudgetReport
          key={report.data.month}
          report={report.data}
          workspace={workspace}
          disabled={report.isPlaceholderData}
          changeMonth={setMonth}
          onClose={onClose}
        />
      )}
    </DialogContent>
  )
}

function BudgetReport({
  report,
  workspace,
  disabled,
  changeMonth,
  onClose,
}: Props & {
  report: Report
  disabled: boolean
  changeMonth: (month: string) => void
}) {
  const { t } = useTranslation(['extend', 'common', 'time', 'app', 'appApi'])
  // Preserve the revision behind the user's draft across background refetches.
  const [expected] = useState(report.monthly_limit_usd)
  const update = useMutation(
    budget.put.mutationOptions({ meta: { errorToast: false }, onSuccess: onClose }),
  )
  const editable = report.current_month && workspace.status === 'normal'
  const busy = disabled || update.isPending
  const unlimited = t(($) => $['license.unlimited'], { ns: 'common' })
  const limit = t(($) => $['systemManage.workspaces.budget.limit'])
  const used = t(($) => $['systemManage.workspaces.budget.used'])
  const charges = t(($) => $['systemManage.workspaces.budget.charges'])
  const conflict = isDefinedError(update.error) && update.error.code === 'workspace_budget_conflict'
  return (
    <Form<{ limit: string }>
      className="contents"
      onFormSubmit={({ limit }) => {
        if (busy || !editable || conflict) return
        const value = limit.trim()
        update.mutate({
          params: { workspace_id: workspace.id },
          body: { monthly_limit_usd: value || null, expected_limit_usd: expected },
        })
      }}
    >
      <DialogBody aria-busy={disabled}>
        <div className="flex min-h-120 flex-col gap-4 system-sm-regular text-text-secondary">
          <div className="flex items-center justify-between gap-2">
            <Button
              type="button"
              disabled={busy}
              onClick={() => changeMonth(shiftMonth(report.month, -1))}
            >
              {t(($) => $['picker.previousMonth'], { ns: 'time' })}
            </Button>
            <div className="min-w-0 text-center wrap-anywhere">
              <p className="system-sm-semibold text-text-primary">{report.month}</p>
              <p className="system-xs-regular">{report.timezone} · USD</p>
            </div>
            <Button
              type="button"
              disabled={busy || report.current_month}
              onClick={() => changeMonth(shiftMonth(report.month, 1))}
            >
              {t(($) => $['picker.nextMonth'], { ns: 'time' })}
            </Button>
          </div>
          <dl className="grid grid-cols-2 gap-3 rounded-xl bg-background-section p-3 sm:grid-cols-3">
            {[
              [limit, report.current_month ? (report.monthly_limit_usd ?? unlimited) : '—'],
              [used, report.used_usd],
              [
                t(($) => $['systemManage.quota.table.balance']),
                report.current_month ? (report.remaining_usd ?? unlimited) : '—',
              ],
              [charges, report.charge_count],
              [t(($) => $['systemManage.workspaces.budget.personal']), report.personal_usage_usd],
              [t(($) => $['apiKeyModal.apiSecretKey'], { ns: 'appApi' }), report.key_usage_usd],
              [
                t(($) => $['systemManage.workspaces.budget.unpricedAudio']),
                report.unpriced_audio_count,
              ],
              [
                t(($) => $['systemManage.workspaces.budget.unpricedModel']),
                report.unpriced_model_count,
              ],
            ].map(([label, value]) => (
              <div key={label} className="wrap-anywhere">
                <dt className="system-xs-regular">{label}</dt>
                <dd className="system-sm-semibold text-text-primary tabular-nums">{value}</dd>
              </div>
            ))}
          </dl>
          <p>{t(($) => $['systemManage.workspaces.budget.overlap'])}</p>
          {editable && (
            <Field
              name="limit"
              validate={(value) =>
                typeof value === 'string' &&
                (!value.trim() || /^(?:0|[1-9]\d{0,8})(?:\.\d{1,7})?$/.test(value.trim()))
                  ? undefined
                  : t(($) => $['systemManage.workspaces.budget.invalid'])
              }
            >
              <FieldLabel>{limit} (USD)</FieldLabel>
              <Input
                inputMode="decimal"
                autoComplete="off"
                defaultValue={expected ?? ''}
                placeholder={unlimited}
                readOnly={busy || conflict}
              />
              <FieldError />
              <FieldDescription>
                {t(($) => $['systemManage.workspaces.budget.hint'])}
              </FieldDescription>
            </Field>
          )}
          <table className="w-full table-fixed text-end tabular-nums">
            <caption className="pb-2 text-start system-sm-semibold text-text-primary">
              {t(($) => $['systemManage.workspaces.budget.apps'])}
            </caption>
            <thead className="system-xs-medium text-text-tertiary">
              <tr>
                <th scope="col" className="w-2/5 text-start">
                  {t(($) => $['newApp.name'], { ns: 'app' })}
                </th>
                <th scope="col" className="text-end">
                  {charges}
                </th>
                <th scope="col" className="text-end">
                  {used}
                </th>
              </tr>
            </thead>
            <tbody>
              {report.apps.length === 0 && (
                <tr>
                  <td colSpan={3} className="py-3 text-center">
                    {t(($) => $.noData, { ns: 'common' })}
                  </td>
                </tr>
              )}
              {report.apps.map((app) => (
                <tr key={app.app_id} className="border-t border-divider-regular wrap-anywhere">
                  <th scope="row" className="py-2 text-start font-normal">
                    {app.app_name ?? app.app_id}
                  </th>
                  <td>{app.charge_count}</td>
                  <td>{app.used_usd}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </DialogBody>
      {update.error && (
        <p role="alert" className="px-6 system-sm-regular text-text-destructive">
          {conflict
            ? t(($) => $['systemManage.workspaces.dialog.conflict'])
            : (getErrorMessage(update.error) ?? t(($) => $['api.actionFailed'], { ns: 'common' }))}
        </p>
      )}
      <DialogFooter>
        <DialogClose render={<Button type="button" />}>
          {t(($) => $['operation.close'], { ns: 'common' })}
        </DialogClose>
        {editable && (
          <Button
            type="submit"
            variant="primary"
            loading={update.isPending}
            disabled={busy || conflict}
          >
            {t(($) => $['operation.save'], { ns: 'common' })}
          </Button>
        )}
      </DialogFooter>
    </Form>
  )
}
