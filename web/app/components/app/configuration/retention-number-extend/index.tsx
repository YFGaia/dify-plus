import { useTranslation } from 'react-i18next'
import ParamItem from '@/app/components/base/param-item'
import { useDebugConfigurationContext } from '@/context/debug-configuration'
import { env } from '@/env'

export default function RetentionNumber() {
  const { t } = useTranslation(['workflow'])
  const { retentionNumber, setRetentionNumber, readonly } = useDebugConfigurationContext()
  const defaultCount = env.NEXT_PUBLIC_CONTEXT_RETENTION_DEFAULT_COUNT
  const enabled = retentionNumber !== 999

  return (
    <ParamItem
      id="retention_number"
      className="mt-2 rounded-xl bg-background-section-burn p-3"
      name={t(($) => $['nodes.common.memory.memory'])}
      noTooltip
      hasSwitch
      disabled={readonly}
      enable={enabled}
      onSwitchChange={(_, checked) => setRetentionNumber(checked ? defaultCount : 999)}
      value={enabled ? retentionNumber : defaultCount}
      min={env.NEXT_PUBLIC_CONTEXT_RETENTION_MIN_COUNT}
      max={env.NEXT_PUBLIC_CONTEXT_RETENTION_MAX_COUNT}
      step={1}
      onChange={(_, value) => setRetentionNumber(value)}
    />
  )
}
