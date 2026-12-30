import { useMutation, useSuspenseQuery } from '@tanstack/react-query'
import { useAtomValue } from 'jotai'
import { useParams } from 'react-router'
import { getAppEditorPermissions } from '@/app/components/app/editor-permissions'
import { permissionContextAtom } from '@/context/permission-state'
import { currentWorkspaceAtom, currentWorkspaceLoadingAtom } from '@/context/workspace-state'
import { consoleQuery } from '@/service/console'

export function useConfigurationAppContext() {
  const isLoadingCurrentWorkspace = useAtomValue(currentWorkspaceLoadingAtom)
  const currentWorkspace = useAtomValue(currentWorkspaceAtom)
  const permissionContext = useAtomValue(permissionContextAtom)
  const { appId = '' } = useParams<{ appId: string }>()
  const { data: appDetail } = useSuspenseQuery(
    consoleQuery.apps.byAppId.get.queryOptions({ input: { params: { app_id: appId } } }),
  )
  const serverLatestPublishedAt = appDetail.model_config?.updated_at
  const appACLCapabilities = getAppEditorPermissions(appDetail, permissionContext)
  const { mutateAsync: updateModelConfig } = useMutation(
    consoleQuery.apps.byAppId.modelConfig.post.mutationOptions(),
  )

  return {
    appACLCapabilities,
    appDetail,
    appId,
    configurationReadonly: !appACLCapabilities.canEdit,
    currentWorkspace,
    isLoadingCurrentWorkspace,
    serverLatestPublishedAt,
    updateModelConfig,
  }
}
