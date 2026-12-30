import type {
  ResourcePolicyAppsResponse,
  ResourcePolicyAuditItemResponse,
} from '@dify/contracts/api/console/resource-access-extend/types.gen'
import { zResourcePolicyAuditResponse } from '@dify/contracts/api/console/resource-access-extend/zod.gen'
import { Button } from '@langgenius/dify-ui/button'
import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { LoadingPlaceholder } from '@/app/components/base/loading-placeholder'
import { consoleQuery } from '@/service/console'
import { PolicySelect } from './policy-select'
import { accessReadOptions, displayNames, matchesResource } from './read'
import { ReadError } from './read-error'
import { useAccessLabels } from './use-access-labels'

type PolicyAuditProps = {
  workspaceId: string
  accountId: string
  apps: ResourcePolicyAppsResponse['items']
  members: ResourcePolicyAppsResponse['members']
  onOpen: (appId: string) => void
}

function AuditEntry({
  entry,
  app,
  names,
  onOpen,
}: {
  entry: ResourcePolicyAuditItemResponse
  app?: string
  names: Record<string, string>
  onOpen: PolicyAuditProps['onOpen']
}) {
  const { t } = useTranslation(['permission', 'common'])
  const { modes, states, templates } = useAccessLabels()
  const member = (id: string) => names[id] ?? `…${id.slice(-6)}`
  const unselected = t(($) => $['plus.unselected'])
  return (
    <li className="space-y-1 py-3 system-sm-regular wrap-anywhere text-text-secondary">
      <div className="flex items-center justify-between gap-2">
        <span className="system-sm-medium text-text-primary">
          {app ?? entry.name} ·{' '}
          {t(($) => $['about.version'], { ns: 'common', version: entry.revision })}
        </span>
        {app && (
          <Button size="sm" variant="ghost" onClick={() => onOpen(entry.app_id)}>
            {t(($) => $['checklist.manage'])}
            <span className="sr-only">{app}</span>
          </Button>
        )}
      </div>
      <div className="system-xs-regular text-text-tertiary">
        {member(entry.actor_id)} ·{' '}
        {entry.action === 'restore'
          ? t(($) => $['plus.restore'])
          : t(($) => $['operation.save'], { ns: 'common' })}{' '}
        · <time dateTime={entry.created_at}>{new Date(entry.created_at).toLocaleString()}</time>
      </div>
      <div>
        {entry.previous_mode && entry.previous_state ? (
          <>
            {modes[entry.previous_mode]} · {states[entry.previous_state]} →{' '}
          </>
        ) : (
          <p className="text-text-warning">{t(($) => $['plus.missingPrevious'])}</p>
        )}
        {modes[entry.mode]} · {states[entry.state]}
      </div>
      {entry.changes.length > 0 && (
        <details>
          <summary className="cursor-pointer system-xs-medium">
            {t(($) => $['changes.count'], { count: entry.changes.length })}
          </summary>
          {entry.changes.map(({ account_id, before, after }) => (
            <div key={account_id} className="mt-1 system-xs-regular">
              {member(account_id)} · {before ? templates[before] : unselected} →{' '}
              {after ? templates[after] : unselected}
              {before === after && <> · {t(($) => $['plus.rebound'])}</>}
            </div>
          ))}
        </details>
      )}
    </li>
  )
}

export function PolicyAudit({ workspaceId, accountId, apps, members, onOpen }: PolicyAuditProps) {
  const { t } = useTranslation(['permission', 'common'])
  const [page, setPage] = useState(1)
  const [app, setApp] = useState('all')
  const [actor, setActor] = useState('all')
  const appNames = displayNames(apps.map((item) => [item.app_id, item.name]))
  const names = displayNames(members.map((item) => [item.account_id, item.name]))
  const audit = consoleQuery.resourceAccessExtend.audit.get
  const input = {
    query: {
      page,
      ...(app !== 'all' && { app_id: app }),
      ...(actor !== 'all' && { actor_id: actor }),
    },
  }
  const query = useQuery(
    audit.queryOptions({
      ...accessReadOptions(audit.key({ input, type: 'query' }), workspaceId, accountId),
      input,
      select: (data) => zResourcePolicyAuditResponse.parse(data),
    }),
  )
  const data = query.data
  const allApps = t(($) => $['plus.allApps'])
  const allActors = t(($) => $['plus.allActors'])
  return (
    <>
      <div className="grid grid-cols-2 gap-2">
        <PolicySelect
          label={allApps}
          value={app}
          options={{ all: allApps, ...appNames }}
          onChange={(value) => {
            setApp(value)
            setPage(1)
          }}
        />
        <PolicySelect
          label={allActors}
          value={actor}
          options={{ all: allActors, ...names }}
          onChange={(value) => {
            setActor(value)
            setPage(1)
          }}
        />
      </div>
      {query.isPending || !query.isFetchedAfterMount ? (
        <LoadingPlaceholder className="py-10" />
      ) : query.isError ||
        query.isPlaceholderData ||
        !data ||
        !matchesResource(workspaceId, data.workspace_id) ? (
        <ReadError retry={() => void query.refetch()} />
      ) : (
        <>
          {data.items.length === 0 && (
            <p className="py-4 system-sm-regular text-text-tertiary">
              {t(($) => $.noData, { ns: 'common' })}
            </p>
          )}
          <ul className="divide-y divide-divider-subtle">
            {data.items.map((entry) => (
              <AuditEntry
                key={`${entry.app_id}/${entry.revision}`}
                entry={entry}
                app={appNames[entry.app_id]}
                names={names}
                onOpen={onOpen}
              />
            ))}
          </ul>
          {(page > 1 || data.has_more) && (
            <div className="flex items-center justify-end gap-2 py-2 system-sm-regular">
              <Button size="sm" disabled={page === 1} onClick={() => setPage(page - 1)}>
                {t(($) => $['pagination.previous'], { ns: 'common' })}
              </Button>
              {page}
              <Button size="sm" disabled={!data.has_more} onClick={() => setPage(page + 1)}>
                {t(($) => $['pagination.next'], { ns: 'common' })}
              </Button>
            </div>
          )}
        </>
      )}
    </>
  )
}
