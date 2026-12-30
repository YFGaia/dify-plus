import { Button } from '@langgenius/dify-ui/button'
import { useTranslation } from 'react-i18next'

export function ReadError({ retry }: { retry: () => void }) {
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
