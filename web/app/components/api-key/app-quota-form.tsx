import type {
  ApiKeyQuotaPayload,
  AppApiKeyResponse,
} from '@dify/contracts/api/console/apps/types.gen'
import { Button } from '@langgenius/dify-ui/button'
import { Input } from '@langgenius/dify-ui/input'
import { useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import DayLimitItemExtend from '@/app/components/base/param-item/day-limit-item-extend'
import MonthLimitItemExtend from '@/app/components/base/param-item/month-limit-item-extend'

export function AppQuotaForm({
  apiKey,
  pending,
  failed,
  onSubmit,
}: {
  apiKey?: AppApiKeyResponse
  pending: boolean
  failed: boolean
  onSubmit: (body: ApiKeyQuotaPayload) => void
}) {
  const { t } = useTranslation(['appApi', 'common', 'extend'])
  const descriptionId = useId()
  const [description, setDescription] = useState(apiKey?.description ?? '')
  const [dayLimit, setDayLimit] = useState(apiKey?.day_limit_quota ?? -1)
  const [monthLimit, setMonthLimit] = useState(apiKey?.month_limit_quota ?? -1)
  const [submitted, setSubmitted] = useState(false)
  const validLimits = [dayLimit, monthLimit].every(
    (value) => Number.isFinite(value) && (value === -1 || value >= 0),
  )

  return (
    <form
      className="flex flex-col gap-4"
      // The quota contract allows any nonnegative amount or -1. The legacy
      // controls' increment step must not impose an additional submit constraint.
      noValidate
      onSubmit={(event) => {
        event.preventDefault()
        setSubmitted(true)
        if (!pending && validLimits && description.length <= 50)
          onSubmit({ description, day_limit_quota: dayLimit, month_limit_quota: monthLimit })
      }}
    >
      <label htmlFor={descriptionId}>
        {t(($) => $['apiKeyModal.descriptionPlaceholder'], { ns: 'extend' })}
      </label>
      <Input
        id={descriptionId}
        value={description}
        maxLength={50}
        disabled={pending}
        onChange={(event) => setDescription(event.target.value)}
      />
      <DayLimitItemExtend
        value={dayLimit}
        enable={!pending}
        onChange={(_key, value) => setDayLimit(value)}
      />
      <MonthLimitItemExtend
        value={monthLimit}
        enable={!pending}
        onChange={(_key, value) => setMonthLimit(value)}
      />
      {submitted && !validLimits && (
        <p role="alert">
          {t(($) => $['systemManage.quota.editDialog.invalidInput'], { ns: 'extend' })}
          {'; '}
          {t(($) => $['apiKeyModal.noLimitTips'], { ns: 'extend' })}
        </p>
      )}
      {failed && <p role="alert">{t(($) => $['api.actionFailed'], { ns: 'common' })}</p>}
      <Button type="submit" loading={pending}>
        {apiKey
          ? t(($) => $['operation.save'], { ns: 'common' })
          : t(($) => $['operation.create'], { ns: 'common' })}
      </Button>
    </form>
  )
}
