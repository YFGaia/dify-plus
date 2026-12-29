import type { consoleClient } from '@/service/console'
import { Switch } from '@langgenius/dify-ui/switch'
import { useMutation, useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { toast } from '@/app/notifications'
import { useSystemManagementAccess } from '@/features/system-management/access'
import { consoleQuery } from '@/service/console'
import { useRequestErrorDescriber } from '@/service/use-request-error-message'

type OAuth2ConfigType = Awaited<
  ReturnType<typeof consoleClient.systemManageExtend.integration.oauth2.get>
>
type OAuth2ConfigFieldKey = keyof OAuth2ConfigType['config']

const OAuth2Config = () => {
  const { t } = useTranslation(['extend', 'common'])
  const describeError = useRequestErrorDescriber()
  const { accountId, workspaceId } = useSystemManagementAccess()
  const operation = consoleQuery.systemManageExtend.integration.oauth2
  const {
    data,
    isPending: loading,
    isError,
  } = useQuery(
    operation.get.queryOptions({
      queryKey: [...operation.get.queryKey(), { accountId, workspaceId }],
      gcTime: 0,
    }),
  )
  const [draft, setDraft] = useState<OAuth2ConfigType>()
  const { mutate: save, isPending: saving } = useMutation(
    operation.post.mutationOptions({
      gcTime: 0,
      meta: { errorToast: false },
      onSuccess() {
        setDraft(undefined)
        toast.success(t(($) => $['systemManage.common.saveSuccess'], { ns: 'extend' }))
      },
      onError() {
        toast.error(t(($) => $['systemManage.common.saveFailed'], { ns: 'extend' }))
      },
    }),
  )
  const { mutate: test, isPending: testing } = useMutation(
    operation.test.post.mutationOptions({
      gcTime: 0,
      meta: { errorToast: false },
      onSuccess({ result, message }) {
        if (result === 'success') {
          toast.success(message || t(($) => $['systemManage.common.testSuccess'], { ns: 'extend' }))
          return
        }
        if (result === 'warning' && message) {
          toast.warning(message)
          return
        }
        toast.error(message || t(($) => $['systemManage.common.testFailed'], { ns: 'extend' }))
      },
      onError(error) {
        toast.error(describeError(error))
      },
    }),
  )
  if (loading)
    return <p role="status">{t(($) => $['systemManage.common.loading'], { ns: 'extend' })}</p>
  if (isError || !data)
    return <p role="alert">{t(($) => $['api.actionFailed'], { ns: 'common' })}</p>
  const config = draft ?? data
  const updateConfig = (key: OAuth2ConfigFieldKey, value: string) => {
    setDraft({ ...config, config: { ...config.config, [key]: value } })
  }

  const fields: Array<{ key: OAuth2ConfigFieldKey; label: string }> = [
    { key: 'server_url', label: t(($) => $['systemManage.oauth2.serverUrl'], { ns: 'extend' }) },
    {
      key: 'authorize_url',
      label: t(($) => $['systemManage.oauth2.authorizeUrl'], { ns: 'extend' }),
    },
    { key: 'token_url', label: t(($) => $['systemManage.oauth2.tokenUrl'], { ns: 'extend' }) },
    {
      key: 'userinfo_url',
      label: t(($) => $['systemManage.oauth2.userinfoUrl'], { ns: 'extend' }),
    },
    { key: 'scope', label: t(($) => $['systemManage.oauth2.scope'], { ns: 'extend' }) },
    { key: 'button_text', label: t(($) => $['systemManage.oauth2.buttonText'], { ns: 'extend' }) },
    { key: 'logout_url', label: t(($) => $['systemManage.oauth2.logoutUrl'], { ns: 'extend' }) },
    {
      key: 'redirect_uri',
      label: t(($) => $['systemManage.oauth2.redirectUri'], { ns: 'extend' }),
    },
  ]

  return (
    <div className="max-w-[640px] space-y-6">
      {/* 启用状态 */}
      <div className="flex items-center justify-between">
        <span className="text-sm font-medium text-text-secondary">
          {t(($) => $['systemManage.common.enable'], { ns: 'extend' })}
        </span>
        <div className="flex items-center gap-3">
          <span
            className={`text-xs font-medium ${config.status ? 'text-text-accent' : 'text-text-tertiary'}`}
          >
            {t(
              ($) =>
                config.status
                  ? $['systemManage.common.enabled']
                  : $['systemManage.common.disabled'],
              { ns: 'extend' },
            )}
          </span>
          <Switch
            checked={config.status}
            onCheckedChange={(status: boolean) => setDraft({ ...config, status })}
            aria-label={t(($) => $['systemManage.common.enable'], { ns: 'extend' })}
          />
        </div>
      </div>

      {/* 顶层字段 */}
      <div className="space-y-1">
        <label className="text-sm font-medium text-text-secondary">
          {t(($) => $['systemManage.oauth2.clientId'], { ns: 'extend' })}
        </label>
        <input
          type="text"
          value={config.app_id || ''}
          onChange={(e) => setDraft({ ...config, app_id: e.target.value })}
          className="w-full rounded-lg border border-components-input-border-active bg-components-input-bg-normal px-3 py-2 text-sm text-text-primary outline-none focus:ring-1 focus:ring-components-input-border-active"
        />
      </div>
      <div className="space-y-1">
        <label className="text-sm font-medium text-text-secondary">
          {t(($) => $['systemManage.oauth2.clientSecret'], { ns: 'extend' })}
        </label>
        <input
          type="password"
          value={config.app_secret || ''}
          onChange={(e) => setDraft({ ...config, app_secret: e.target.value })}
          className="w-full rounded-lg border border-components-input-border-active bg-components-input-bg-normal px-3 py-2 text-sm text-text-primary outline-none focus:ring-1 focus:ring-components-input-border-active"
        />
      </div>

      {/* Config 字段 */}
      {fields.map((field) => (
        <div key={field.key} className="space-y-1">
          <label className="text-sm font-medium text-text-secondary">{field.label}</label>
          <input
            type="text"
            value={config.config?.[field.key] || ''}
            onChange={(e) => updateConfig(field.key, e.target.value)}
            className="w-full rounded-lg border border-components-input-border-active bg-components-input-bg-normal px-3 py-2 text-sm text-text-primary outline-none focus:ring-1 focus:ring-components-input-border-active"
            placeholder={field.label}
          />
        </div>
      ))}

      {/* 操作按钮 */}
      <div className="flex gap-3 pt-2">
        <button
          onClick={() => save({ body: config })}
          disabled={saving || testing}
          className="rounded-lg bg-components-button-primary-bg px-4 py-2 text-sm font-medium text-components-button-primary-text hover:bg-components-button-primary-bg-hover disabled:opacity-50"
        >
          {saving
            ? t(($) => $['systemManage.common.saving'], { ns: 'extend' })
            : t(($) => $['systemManage.common.save'], { ns: 'extend' })}
        </button>
        <button
          onClick={() => test({ body: { config: config.config } })}
          disabled={saving || testing}
          className="rounded-lg border border-components-button-secondary-border bg-components-button-secondary-bg px-4 py-2 text-sm font-medium text-components-button-secondary-text hover:bg-components-button-secondary-bg-hover disabled:opacity-50"
        >
          {testing
            ? t(($) => $['systemManage.common.testing'], { ns: 'extend' })
            : t(($) => $['systemManage.common.test'], { ns: 'extend' })}
        </button>
      </div>
    </div>
  )
}

export default OAuth2Config
