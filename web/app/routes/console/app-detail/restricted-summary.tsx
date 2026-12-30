import type { AppDetailWithSite } from '@dify/contracts/api/console/apps/types.gen'
import { Button } from '@langgenius/dify-ui/button'
import { useMutation } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { toast } from '@/app/notifications'
import { consoleQuery } from '@/service/console'
import { formatTime } from '@/utils/time'

// Reviewing a summary or publishing a saved workflow must never load the graph
// editor. Its normal publish action synchronizes local changes first.
export function RestrictedSummary({ app, publish }: { app: AppDetailWithSite; publish: boolean }) {
  const { t } = useTranslation(['common', 'workflow', 'permission'])
  const [confirming, setConfirming] = useState(false)
  const release = useMutation(consoleQuery.apps.byAppId.workflows.publish.post.mutationOptions())
  const publishedAt = app.workflow?.created_at
  const canPublish = publish && (app.mode === 'workflow' || app.mode === 'advanced-chat')
  const submit = () => {
    if (!confirming) {
      setConfirming(true)
      return
    }
    release.mutate(
      { params: { app_id: app.id }, body: {} },
      {
        onSuccess: (data) => {
          setConfirming(false)
          if (data.warning) toast.warning(data.warning)
          else toast.success(t(($) => $['api.actionSuccess']))
        },
      },
    )
  }
  return (
    <section className="mx-auto mt-12 max-w-xl rounded-2xl border border-divider-subtle bg-components-panel-bg p-6 shadow-xs">
      <h1 className="title-xl-semi-bold text-text-primary">{app.name}</h1>
      {app.description && (
        <p className="mt-2 system-sm-regular break-words text-text-secondary">{app.description}</p>
      )}
      <div className="mt-4 border-t border-divider-subtle pt-4 system-sm-regular text-text-tertiary">
        {publishedAt ? (
          <>
            {t(($) => $['common.latestPublished'], { ns: 'workflow' })} ·{' '}
            {formatTime({ date: publishedAt * 1000, dateFormat: 'YYYY-MM-DD HH:mm' })}
          </>
        ) : (
          t(($) => $['common.notPublishedYet'], { ns: 'workflow' })
        )}
      </div>
      {canPublish && (
        <div className="mt-5 flex flex-wrap items-center gap-2">
          <p className="grow system-sm-regular text-text-secondary">
            {t(($) => $['plus.publisherHint'], { ns: 'permission' })}
          </p>
          {confirming && (
            <Button disabled={release.isPending} onClick={() => setConfirming(false)}>
              {t(($) => $['operation.cancel'])}
            </Button>
          )}
          <Button variant="primary" disabled={release.isPending} onClick={submit}>
            {confirming && <>{t(($) => $['operation.confirm'])} · </>}
            {t(($) => $['common.publish'], { ns: 'workflow' })}
          </Button>
        </div>
      )}
    </section>
  )
}
