import { useTranslation } from 'react-i18next'
import { useAccessLabels } from './use-access-labels'

export function Actions({ actions }: { actions: string[] }) {
  const { t } = useTranslation(['permission', 'common', 'appDebug'])
  const labels: Record<string, string> = {
    use: t(($) => $['plus.use']),
    view: t(($) => $['level.view']),
    debug: t(($) => $['operation.debugConfig'], { ns: 'appDebug' }),
    edit: t(($) => $['operation.edit'], { ns: 'common' }),
    publish: t(($) => $['operation.applyConfig'], { ns: 'appDebug' }),
    logs: t(($) => $['operation.log'], { ns: 'common' }),
    export: t(($) => $['operation.export'], { ns: 'common' }),
    manage: t(($) => $['checklist.manage']),
  }
  return actions.length
    ? actions.map((action) => labels[action] ?? action).join(' · ')
    : t(($) => $['level.none'])
}

export function PermissionSets({ sets }: { sets: Record<string, string[]> }) {
  const { t } = useTranslation(['permission'])
  const labels: Record<string, string> = useAccessLabels().templates
  return (
    <dl className="divide-y divide-divider-subtle">
      {Object.entries(sets).map(([key, actions]) => (
        <div key={key} className="flex items-center gap-4 py-4">
          <dt className="w-1/3 system-sm-medium text-text-secondary">{labels[key] ?? key}</dt>
          <dd className="system-sm-regular text-text-tertiary">
            {key === 'inherit' ? t(($) => $['plus.ceiling']) : <Actions actions={actions} />}
            {key === 'publisher' && (
              <p className="mt-1 system-xs-regular">{t(($) => $['plus.publisherHint'])}</p>
            )}
          </dd>
        </div>
      ))}
    </dl>
  )
}

type MemberPermissionsProps = {
  ceiling: string[]
  actions: string[]
  before?: string[]
  pending?: boolean
  blocked: string[]
}

export function MemberPermissions({
  ceiling,
  actions,
  before,
  blocked,
  pending,
}: MemberPermissionsProps) {
  const { t } = useTranslation(['permission'])
  const added = before ? actions.filter((action) => !before.includes(action)) : []
  const removed = before?.filter((action) => !actions.includes(action)) ?? []
  return (
    <div className="space-y-0.5 system-xs-regular text-text-tertiary">
      <div>
        {t(($) => $['plus.ceiling'])} · <Actions actions={ceiling} />
      </div>
      {!pending && (
        <div className="text-text-secondary">
          {t(($) => $['plus.after'])} · <Actions actions={actions} />
        </div>
      )}
      {added.length > 0 && (
        <div className="text-text-success">
          {t(($) => $['changes.added'])} · <Actions actions={added} />
        </div>
      )}
      {removed.length > 0 && (
        <div className="text-text-destructive">
          {t(($) => $['changes.removed'])} · <Actions actions={removed} />
        </div>
      )}
      {!pending && blocked.length > 0 && (
        <div className="text-text-warning">
          {t(($) => $['plus.blocked'])} · <Actions actions={blocked} />
        </div>
      )}
    </div>
  )
}
