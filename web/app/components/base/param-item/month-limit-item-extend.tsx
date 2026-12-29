import { memo } from 'react'
import { useTranslation } from 'react-i18next'
import ParamItem from '.'

type Props = {
  className?: string
  value: number
  onChange: (key: string, value: number) => void
  enable: boolean
}

const VALUE_LIMIT = {
  default: -1,
  step: 10,
  min: -1,
  max: 9999,
}

const key = 'month_limit_quota'
const MonthLimitItemExtend = ({ className, value, enable, onChange }: Props) => {
  const { t } = useTranslation(['extend'])
  const handleParamChange = (key: string, value: number) => {
    let notOutRangeValue = Number.parseFloat(value.toFixed(2))
    notOutRangeValue = Math.max(VALUE_LIMIT.min, notOutRangeValue)
    notOutRangeValue = Math.min(VALUE_LIMIT.max, notOutRangeValue)
    onChange(key, notOutRangeValue)
  }
  return (
    <ParamItem
      className={className}
      id={key}
      name={t(($) => $['apiKeyModal.monthLimitItemName'], { ns: 'extend' })}
      tip={t(($) => $['apiKeyModal.noLimitTips'], { ns: 'extend' }) as string}
      {...VALUE_LIMIT}
      value={value}
      enable={enable}
      onChange={handleParamChange}
    />
  )
}
export default memo(MonthLimitItemExtend)
