import type { Ref } from 'react'
import type { DraftStatus } from './editor'
import {
  zResourcePolicyAppsResponse,
  zResourcePolicyDetailResponse,
} from '@dify/contracts/api/console/resource-access-extend/zod.gen'
import {
  AlertDialog,
  AlertDialogCancelButton,
  AlertDialogConfirmButton,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@langgenius/dify-ui/alert-dialog'
import { Button } from '@langgenius/dify-ui/button'
import { useQuery } from '@tanstack/react-query'
import { useAtomValue } from 'jotai'
import { useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { LoadingPlaceholder } from '@/app/components/base/loading-placeholder'
import { permissionContextAtom } from '@/context/permission-state'
import { currentWorkspaceAtom } from '@/context/workspace-state'
import { consoleQuery } from '@/service/console'
import { PolicyAudit } from './audit'
import { PolicyEditor } from './editor'
import { PermissionSets } from './permissions'
import { PolicySelect } from './policy-select'
import { accessReadOptions, displayNames, matchesResource } from './read'
import { ReadError } from './read-error'
import { MemberReview } from './review'

export function PlusSettings({ catalog = false }: { catalog?: boolean }) {
  const { t } = useTranslation(['permission', 'common'])
  const { currentUserId, plusAccessConfigAvailable } = useAtomValue(permissionContextAtom)
  const workspace = useAtomValue(currentWorkspaceAtom)
  const [view, setView] = useState<'apps' | 'review' | 'audit'>('apps')
  const [selected, setSelected] = useState('')
  const [keepEditor, setKeepEditor] = useState(false)
  const draftRef = useRef<DraftStatus>(null)
  const [pending, setPending] = useState<{ id: string; scope: string }>()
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
  const appId = data.items.find((app) => app.app_id === selected)?.app_id ?? data.items[0]?.app_id
  // Pin the initial selection before a catalog refresh can reorder apps under an open draft.
  if (appId && appId !== selected) setSelected(appId)
  const scope = [workspace.id, currentUserId].join('/')
  function openApp(id: string) {
    if (id !== appId && draftRef.current?.isSaving) return
    if (id !== appId && draftRef.current?.isDirty) {
      setPending({ id, scope })
      return
    }
    setSelected(id)
    setView('apps')
  }
  return (
    <>
      <div className="mb-4 flex flex-wrap gap-2">
        {(['apps', 'review', 'audit'] as const).map((item) => (
          <Button
            key={item}
            size="sm"
            aria-pressed={view === item}
            variant={view === item ? 'primary' : 'secondary'}
            onClick={() => {
              // Reopen a clean editor from current server data, even for the same app.
              if (view === 'apps' && item !== 'apps') {
                setKeepEditor(!!(draftRef.current?.isDirty || draftRef.current?.isSaving))
              }
              setView(item)
            }}
          >
            {item === 'apps'
              ? t(($) => $['group.app_acl'])
              : item === 'review'
                ? t(($) => $['plus.review'])
                : t(($) => $['plus.audit'])}
          </Button>
        ))}
      </div>
      {view === 'review' && (
        <MemberReview
          key={scope}
          reloadDirectory={() => void query.refetch()}
          directory={data}
          accountId={currentUserId}
          onOpen={openApp}
        />
      )}
      {view === 'audit' && (
        <PolicyAudit
          key={scope}
          workspaceId={workspace.id}
          accountId={currentUserId}
          apps={data.items}
          members={data.members}
          onOpen={openApp}
        />
      )}
      <div hidden={view !== 'apps'}>
        {appId ? (
          <>
            <div className="mb-4 flex items-center gap-3">
              <span className="system-sm-medium text-text-secondary">
                {t(($) => $['group.app'])}
              </span>
              <div className="min-w-0 flex-1">
                <PolicySelect
                  label={t(($) => $['group.app'])}
                  options={displayNames(data.items.map((item) => [item.app_id, item.name]))}
                  value={appId}
                  onChange={openApp}
                />
              </div>
            </div>
            {(view === 'apps' || keepEditor) && <AppPolicy appId={appId} draftRef={draftRef} />}
          </>
        ) : (
          <p>{t(($) => $.noData, { ns: 'common' })}</p>
        )}
      </div>
      <AlertDialog
        open={pending?.scope === scope}
        onOpenChange={(open) => {
          if (!open) setPending(undefined)
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t(($) => $['discard.title'])}</AlertDialogTitle>
            <AlertDialogDescription>{t(($) => $['discard.description'])}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancelButton>{t(($) => $['discard.keepEditing'])}</AlertDialogCancelButton>
            <AlertDialogConfirmButton
              onClick={() => {
                if (
                  pending?.scope === scope &&
                  data.items.some((item) => item.app_id === pending.id)
                ) {
                  setSelected(pending.id)
                  setView('apps')
                }
                setPending(undefined)
              }}
            >
              {t(($) => $['discard.confirm'])}
            </AlertDialogConfirmButton>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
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

function AppPolicy({ appId, draftRef }: { appId: string; draftRef?: Ref<DraftStatus> }) {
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
      draftRef={draftRef}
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
