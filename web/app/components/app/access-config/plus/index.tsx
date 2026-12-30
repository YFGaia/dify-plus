import {
  zResourcePolicyAppsResponse,
  zResourcePolicyDetailResponse,
} from '@dify/contracts/api/console/resource-access-extend/zod.gen'
import { Button } from '@langgenius/dify-ui/button'
import { useQuery } from '@tanstack/react-query'
import { useAtomValue } from 'jotai'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { LoadingPlaceholder } from '@/app/components/base/loading-placeholder'
import { permissionContextAtom } from '@/context/permission-state'
import { currentWorkspaceAtom } from '@/context/workspace-state'
import { consoleQuery } from '@/service/console'
import { PolicyEditor } from './editor'
import { PermissionSets } from './permissions'
import { PolicySelect } from './policy-select'
import { accessReadOptions, displayNames, matchesResource } from './read'

function ReadError({ retry }: { retry: () => void }) {
  const { t } = useTranslation(['permission', 'common'])
  return (
    <div
      role="alert"
      className="flex items-center gap-3 py-4 system-sm-regular text-text-destructive"
    >
      {t(($) => $.loadFailed)}
      <Button size="sm" onClick={retry}>
        {t(($) => $['operation.retry'], { ns: 'common' })}
      </Button>
    </div>
  )
}

export function PlusSettings({ catalog = false }: { catalog?: boolean }) {
  const { t } = useTranslation(['permission', 'common'])
  const { currentUserId, plusAccessConfigAvailable } = useAtomValue(permissionContextAtom)
  const workspace = useAtomValue(currentWorkspaceAtom)
  const [selected, setSelected] = useState('')
  const list = consoleQuery.resourceAccessExtend.apps.get
  const query = useQuery(
    list.queryOptions({
      ...accessReadOptions(
        list.key(),
        workspace.id,
        plusAccessConfigAvailable ? currentUserId : undefined,
      ),
      select: (data) => zResourcePolicyAppsResponse.parse(data),
    }),
  )
  const data = query.data
  if (!currentUserId || !plusAccessConfigAvailable) return null
  if (query.isPending || !query.isFetchedAfterMount) return <LoadingPlaceholder className="py-10" />
  if (
    query.isError ||
    query.isPlaceholderData ||
    !data ||
    !matchesResource(workspace.id, data.workspace_id)
  )
    return <ReadError retry={() => void query.refetch()} />

  if (catalog)
    return (
      <>
        <h4 className="system-md-semibold text-text-primary">
          {t(($) => $['permissionSet.scope.app'])}
        </h4>
        <PermissionSets
          sets={Object.fromEntries(data.templates.map((item) => [item.template, item.actions]))}
        />
      </>
    )
  if (!data.items[0])
    return (
      <p className="system-sm-regular text-text-tertiary">{t(($) => $.noData, { ns: 'common' })}</p>
    )
  const appId = data.items.find((app) => app.app_id === selected)?.app_id ?? data.items[0].app_id
  return (
    <>
      <div className="mb-4 flex items-center gap-3">
        <span className="system-sm-medium text-text-secondary">{t(($) => $['group.app'])}</span>
        <div className="min-w-0 flex-1">
          <PolicySelect
            label={t(($) => $['group.app'])}
            options={displayNames(data.items.map((item) => [item.app_id, item.name]))}
            value={appId}
            onChange={setSelected}
          />
        </div>
      </div>
      <AppPolicy appId={appId} />
    </>
  )
}

export function PlusAppAccessPage({ appId }: { appId: string }) {
  const { t } = useTranslation(['navigation', 'permission'])
  return (
    <div className="h-full overflow-y-auto bg-background-default-subtle px-6 py-3">
      <h1 className="system-xl-semibold text-text-primary">
        {t(($) => $['settings.resourceAccess'])}
      </h1>
      <p className="mt-0.5 system-sm-regular text-text-tertiary">
        {t(($) => $['accessRule.appDescription'], { ns: 'permission' })}
      </p>
      <div className="max-w-240 pt-8 pb-10 sm:ps-6 sm:pe-14">
        <AppPolicy appId={appId} />
      </div>
    </div>
  )
}

function AppPolicy({ appId }: { appId: string }) {
  const { currentUserId, plusAccessConfigAvailable } = useAtomValue(permissionContextAtom)
  const workspace = useAtomValue(currentWorkspaceAtom)
  const detail = consoleQuery.resourceAccessExtend.apps.byAppId.get
  const query = useQuery(
    detail.queryOptions({
      ...accessReadOptions(
        detail.key(),
        workspace.id,
        plusAccessConfigAvailable ? currentUserId : undefined,
        appId,
      ),
      input: { params: { app_id: appId } },
      select: (data) => zResourcePolicyDetailResponse.parse(data),
    }),
  )
  const [generation, setGeneration] = useState(0)
  const data = query.data
  if (!currentUserId || !plusAccessConfigAvailable) return null
  if (query.isPending || !query.isFetchedAfterMount) return <LoadingPlaceholder className="py-10" />
  if (
    query.isError ||
    query.isPlaceholderData ||
    !data ||
    !matchesResource(workspace.id, data.workspace_id, appId, data.app_id)
  )
    return <ReadError retry={() => void query.refetch()} />
  return (
    <PolicyEditor
      key={[workspace.id, currentUserId, appId, generation].join('/')}
      workspaceName={workspace.name}
      policy={data}
      refreshing={query.isFetching}
      onReload={() => {
        void query.refetch().then((result) => {
          if (result.isSuccess) setGeneration((previous) => previous + 1)
        })
      }}
    />
  )
}
