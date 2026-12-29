import type {
  ApiKeyQuotaPayload,
  AppApiKeyResponse,
} from '@dify/contracts/api/console/apps/types.gen'
import type { ComponentProps } from 'react'
import { Badge } from '@langgenius/dify-ui/badge'
import { Button } from '@langgenius/dify-ui/button'
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogHeaderCloseButton,
  DialogTitle,
  DialogTrigger,
} from '@langgenius/dify-ui/dialog'
import { skipToken, useMutation, useQuery, useSuspenseQuery } from '@tanstack/react-query'
import { useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  API_KEY_LIMIT,
  ApiKeyCreateAction,
  ApiKeyDialogContent,
} from '@/app/components/api-key/api-key-dialog-content'
import { ApiKeyListContent } from '@/app/components/api-key/api-key-list-content'
import { AppQuotaForm } from '@/app/components/api-key/app-quota-form'
import { CreatedApiKeyDialog } from '@/app/components/api-key/created-api-key-dialog'
import { consoleQuery } from '@/service/console'

type ApiSecretKeyButtonProps = {
  appId: string
  canManage: boolean
  disabled?: boolean
}

export function ApiSecretKeyButton({
  appId,
  canManage,
  disabled = false,
}: ApiSecretKeyButtonProps) {
  const { t } = useTranslation(['appApi'])
  const createKey = useMutation(
    consoleQuery.apps.byResourceId.apiKeys.post.mutationOptions({ meta: { errorToast: false } }),
  )
  const updateKey = useMutation(
    consoleQuery.apps.byResourceId.apiKeys.put.mutationOptions({ meta: { errorToast: false } }),
  )
  const deleteKey = useMutation(
    consoleQuery.apps.byResourceId.apiKeys.byApiKeyId.delete.mutationOptions(),
  )
  const pending = createKey.isPending || updateKey.isPending || deleteKey.isPending
  const keys = useQuery(
    consoleQuery.apps.byResourceId.apiKeys.get.queryOptions({
      input: canManage ? { params: { resource_id: appId } } : skipToken,
    }),
  )
  const apiKeyCount = keys.data?.data.length ?? 0
  const buttonDisabled = disabled || !canManage
  return (
    <Dialog
      key={appId}
      onOpenChange={(open, details) => {
        if (!open && pending) details.cancel()
      }}
    >
      <DialogTrigger
        render={<Button variant="secondary" size="md" className="px-3" disabled={buttonDisabled} />}
      >
        <span aria-hidden className="i-ri-key-2-line size-4" />
        {t(($) => $['apiKeyModal.apiSecretKey'])}
        <Badge size="xs" className={buttonDisabled ? 'opacity-50' : undefined}>
          {apiKeyCount}
        </Badge>
      </DialogTrigger>
      <ApiKeyDialogContent
        allowCopy
        showQuota
        closeDisabled={pending}
        limitDescription={t(($) => $['apiKeyModal.keyLimit'], { limit: API_KEY_LIMIT })}
      >
        {canManage && (
          <AppApiKeys
            appId={appId}
            canManage={canManage}
            isSaving={createKey.isPending || updateKey.isPending}
            failed={createKey.isError || updateKey.isError}
            resetError={() => {
              createKey.reset()
              updateKey.reset()
            }}
            isDeleting={deleteKey.isPending}
            createdKey={createKey.data?.token}
            onSave={(body, apiKey, onSuccess) => {
              if (!canManage || pending) return
              const params = { resource_id: appId }
              if (apiKey)
                updateKey.mutate({ params, body: { ...body, id: apiKey.id } }, { onSuccess })
              else createKey.mutate({ params, body }, { onSuccess })
            }}
            onDelete={(keyId, onSuccess) => {
              if (!canManage || pending) return
              deleteKey.mutate({ params: { resource_id: appId, api_key_id: keyId } }, { onSuccess })
            }}
          />
        )}
      </ApiKeyDialogContent>
    </Dialog>
  )
}

type AppApiKeysProps = Pick<ApiSecretKeyButtonProps, 'appId' | 'canManage'> &
  Pick<ComponentProps<typeof ApiKeyListContent>, 'isDeleting' | 'onDelete'> & {
    isSaving: boolean
    failed: boolean
    resetError: () => void
    createdKey: string | undefined
    onSave: (
      body: ApiKeyQuotaPayload,
      apiKey: AppApiKeyResponse | undefined,
      onSuccess: () => void,
    ) => void
  }

function AppApiKeys({
  appId,
  canManage,
  isSaving,
  failed,
  resetError,
  isDeleting,
  createdKey,
  onSave,
  onDelete,
}: AppApiKeysProps) {
  const keys = useSuspenseQuery(
    consoleQuery.apps.byResourceId.apiKeys.get.queryOptions({
      input: { params: { resource_id: appId } },
    }),
  )
  const { t } = useTranslation(['common', 'appApi', 'extend'])
  const [quotaEditor, setQuotaEditor] = useState<{ apiKey?: AppApiKeyResponse }>()
  const openEditor = (apiKey?: AppApiKeyResponse) => {
    if (!canManage || isSaving || isDeleting) return
    resetError()
    setQuotaEditor({ apiKey })
  }
  const [createdOpen, setCreatedOpen] = useState(false)
  const createButtonRef = useRef<HTMLButtonElement>(null)
  const atLimit = keys.data.data.length >= API_KEY_LIMIT
  return (
    <ApiKeyListContent
      apiKeys={keys.data.data}
      canManage={canManage}
      allowCopy
      showQuota
      onEditRequest={(id) => {
        const key = keys.data.data.find((item) => item.id === id)
        if (key) openEditor(key)
      }}
      isDeleting={isDeleting}
      isFetching={keys.isFetching}
      isError={keys.isError}
      onRetry={() => {
        void keys.refetch()
      }}
      onDelete={onDelete}
      finalFocus={createButtonRef}
    >
      <ApiKeyCreateAction
        ref={createButtonRef}
        atLimit={atLimit}
        disabled={!canManage}
        focusableWhenDisabled={canManage}
        onClick={() => openEditor()}
      />
      <Dialog
        open={!!quotaEditor}
        onOpenChange={(open, details) => {
          if (!open && isSaving) details.cancel()
          else if (!open) setQuotaEditor(undefined)
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t(($) => $['apiKeyModal.apiSecretKey'], { ns: 'appApi' })}</DialogTitle>
            <DialogDescription>
              {t(($) => $['apiKeyModal.noLimitTips'], { ns: 'extend' })}
            </DialogDescription>
            <DialogHeaderCloseButton
              aria-label={t(($) => $['operation.close'], { ns: 'common' })}
              disabled={isSaving}
            />
          </DialogHeader>
          <DialogBody>
            {quotaEditor && (
              <AppQuotaForm
                apiKey={quotaEditor.apiKey}
                pending={isSaving}
                failed={failed}
                onSubmit={(body) => {
                  if (!quotaEditor.apiKey && atLimit) return
                  onSave(body, quotaEditor.apiKey, () => {
                    setQuotaEditor(undefined)
                    if (!quotaEditor.apiKey) setCreatedOpen(true)
                  })
                }}
              />
            )}
          </DialogBody>
        </DialogContent>
      </Dialog>
      <CreatedApiKeyDialog
        open={createdOpen}
        onOpenChange={setCreatedOpen}
        value={createdKey}
        finalFocus={createButtonRef}
      />
    </ApiKeyListContent>
  )
}
