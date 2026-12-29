import type {
  AppPartial,
  EnvironmentVariableItemResponse,
} from '@dify/contracts/api/console/apps/types.gen'
import type { AlertDialogHandle } from '@langgenius/dify-ui/alert-dialog'
import type { DialogHandle } from '@langgenius/dify-ui/dialog'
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
import { Dialog, DialogContent } from '@langgenius/dify-ui/dialog'
import { useMutation } from '@tanstack/react-query'
import { useAtomValue } from 'jotai'
import { useRef } from 'react'
import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router'
import { AppMetadataForm } from '@/app/components/app/app-metadata'
import { ExportSecretsDialogContent } from '@/app/components/app/export-secrets-dialog'
import { SwitchAppDialogContent } from '@/app/components/app/switch-app-dialog'
import { useSwitchAppMutation } from '@/app/components/app/switch-app-dialog/use-switch-app-mutation'
import { useExportAppDsl } from '@/app/components/app/use-export-app-dsl'
import { toast } from '@/app/notifications'
import { useExtendPermissions } from '@/context/app-context-extend'
import { permissionContextAtom } from '@/context/permission-state'
import { isCurrentWorkspaceManagerAtom } from '@/context/workspace-state'
import { consoleQuery } from '@/service/console'
import { getRedirectionPath } from '@/utils/app-redirection'
import { getErrorMessage } from '@/utils/error-message'

type ExportSecretsDialogPayload = {
  app: Pick<AppPartial, 'id' | 'name'>
  envList: EnvironmentVariableItemResponse[]
}

export type AppListDialogHandles = {
  edit: DialogHandle<AppPartial>
  duplicate: DialogHandle<AppPartial>
  switchApp: DialogHandle<AppPartial>
  exportSecrets: AlertDialogHandle<ExportSecretsDialogPayload>
  sync: AlertDialogHandle<{ appId: string; synced: boolean }>
}

export function AppListDialogs({ handles }: { handles: AppListDialogHandles }) {
  const { t } = useTranslation(['app', 'common', 'extend'])
  const navigate = useNavigate()
  const permissionContext = useAtomValue(permissionContextAtom)
  const editNameRef = useRef<HTMLInputElement>(null)
  const duplicateNameRef = useRef<HTMLInputElement>(null)
  const editPreparingRef = useRef(false)
  const duplicatePreparingRef = useRef(false)
  const edit = useMutation(
    consoleQuery.apps.byAppId.put.mutationOptions({
      meta: { errorToast: false },
    }),
  )
  const copy = useMutation(
    consoleQuery.apps.byAppId.copy.post.mutationOptions({
      meta: { errorToast: false },
    }),
  )
  const { adminExtend, tenantExtend } = useExtendPermissions()
  const canSync = useAtomValue(isCurrentWorkspaceManagerAtom) && adminExtend && tenantExtend
  const sync = useMutation(consoleQuery.apps.byAppId.sync.put.mutationOptions())
  const unsync = useMutation(consoleQuery.apps.byAppId.sync.delete.mutationOptions())
  const syncing = sync.isPending || unsync.isPending
  const switching = useSwitchAppMutation()
  const secretExport = useExportAppDsl()

  return (
    <>
      <AlertDialog
        handle={handles.sync}
        onOpenChange={(open, details) => {
          if (!open && syncing && details.reason !== 'imperative-action') details.cancel()
        }}
      >
        {({ payload }) => (
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>
                {payload?.synced
                  ? t(($) => $['app.cancelSyncToAppTemplate'], { ns: 'extend' })
                  : t(($) => $['app.confirmSyncApp'], { ns: 'extend' })}
              </AlertDialogTitle>
              <AlertDialogDescription>
                {payload?.synced
                  ? t(($) => $['app.cloneCancelSyncToAppTemplate'], { ns: 'extend' })
                  : t(($) => $['app.confirmSyncAppContent'], { ns: 'extend' })}
              </AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancelButton disabled={syncing}>
                {t(($) => $['operation.cancel'], { ns: 'common' })}
              </AlertDialogCancelButton>
              <AlertDialogConfirmButton
                loading={syncing}
                disabled={!canSync}
                onClick={() => {
                  if (!payload || !canSync || syncing) return
                  const action = payload.synced ? unsync : sync
                  action.mutate(
                    { params: { app_id: payload.appId } },
                    {
                      onSuccess: () => {
                        handles.sync.close()
                        toast.success(t(($) => $['app.syncAppOk'], { ns: 'extend' }))
                      },
                    },
                  )
                }}
              >
                {t(($) => $['operation.confirm'], { ns: 'common' })}
              </AlertDialogConfirmButton>
            </AlertDialogFooter>
          </AlertDialogContent>
        )}
      </AlertDialog>
      <Dialog
        handle={handles.edit}
        disablePointerDismissal
        onOpenChange={(open, details) => {
          if (
            !open &&
            (edit.isPending || editPreparingRef.current) &&
            details.reason !== 'imperative-action'
          )
            details.cancel()
        }}
        onOpenChangeComplete={(open) => {
          if (!open) edit.reset()
        }}
      >
        {({ payload }) => (
          <DialogContent initialFocus={editNameRef}>
            {payload && (
              <AppMetadataForm
                appDetail={payload}
                nameInputRef={editNameRef}
                operation="edit"
                isPending={edit.isPending}
                onPreparingChange={(preparing) => {
                  editPreparingRef.current = preparing
                }}
                error={getErrorMessage(edit.error)}
                onSubmit={(body) => {
                  if (edit.isPending) return
                  edit.mutate(
                    { params: { app_id: payload.id }, body },
                    { onSuccess: () => handles.edit.close() },
                  )
                }}
              />
            )}
          </DialogContent>
        )}
      </Dialog>
      <Dialog
        handle={handles.duplicate}
        onOpenChange={(open, details) => {
          if (
            !open &&
            (copy.isPending || duplicatePreparingRef.current) &&
            details.reason !== 'imperative-action'
          )
            details.cancel()
        }}
        onOpenChangeComplete={(open) => {
          if (!open) copy.reset()
        }}
      >
        {({ payload }) => (
          <DialogContent initialFocus={duplicateNameRef}>
            {payload && (
              <AppMetadataForm
                appDetail={payload}
                nameInputRef={duplicateNameRef}
                operation="duplicate"
                isPending={copy.isPending}
                onPreparingChange={(preparing) => {
                  duplicatePreparingRef.current = preparing
                }}
                error={getErrorMessage(copy.error)}
                onSubmit={({ name, icon_type, icon, icon_background }) => {
                  if (copy.isPending) return
                  copy.mutate(
                    {
                      params: { app_id: payload.id },
                      body: { name, icon_type, icon, icon_background },
                    },
                    {
                      onSuccess: (newApp) => {
                        if (!('mode' in newApp)) {
                          toast.error(t(($) => $['newApp.appCreateFailed'], { ns: 'app' }))
                          return
                        }
                        handles.duplicate.close()
                        void navigate(getRedirectionPath(newApp, permissionContext))
                      },
                    },
                  )
                }}
              />
            )}
          </DialogContent>
        )}
      </Dialog>
      <Dialog
        handle={handles.switchApp}
        disablePointerDismissal
        onOpenChange={(open, details) => {
          if (!open && switching.isPending && details.reason !== 'imperative-action')
            details.cancel()
        }}
        onOpenChangeComplete={(open) => {
          if (!open) switching.reset()
        }}
      >
        {({ payload }) =>
          payload && (
            <SwitchAppDialogContent
              sourceApp={payload}
              isPending={switching.isPending}
              onSubmit={(body, removeOriginal) => {
                if (switching.isPending) return
                switching.mutate(
                  { sourceApp: payload, body, removeOriginal },
                  { onSuccess: () => handles.switchApp.close() },
                )
              }}
            />
          )
        }
      </Dialog>
      <AlertDialog
        handle={handles.exportSecrets}
        onOpenChange={(open, details) => {
          if (!open && secretExport.isExporting && details.reason !== 'imperative-action')
            details.cancel()
        }}
        onOpenChangeComplete={(open) => {
          if (!open) secretExport.reset()
        }}
      >
        {({ payload }) =>
          payload && (
            <ExportSecretsDialogContent
              envList={payload.envList}
              errorMessage={secretExport.errorMessage}
              isExporting={secretExport.isExporting}
              onConfirm={async (includeSecret) => {
                if (secretExport.isExporting) return
                const result = await secretExport.exportAppDsl({
                  appId: payload.app.id,
                  appName: payload.app.name,
                  includeSecret,
                  feedback: 'dialog',
                })
                if (result.status === 'downloaded') handles.exportSecrets.close()
              }}
            />
          )
        }
      </AlertDialog>
    </>
  )
}
