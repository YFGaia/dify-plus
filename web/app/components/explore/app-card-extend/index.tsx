import type { InstalledApp } from '@/service/explore'
import { Button } from '@langgenius/dify-ui/button'
import { cn } from '@langgenius/dify-ui/cn'
import { useTranslation } from 'react-i18next'
import { AppTypeIcon } from '@/app/components/app/type-selector'
import AppIcon from '@/app/components/base/app-icon'

export type AppCardProps = {
  app: InstalledApp
  canCreate: boolean
  onCreate: () => void
  isExplore: boolean
}

const AppCard = ({ app, canCreate, onCreate, isExplore }: AppCardProps) => {
  const { t } = useTranslation(['app', 'extend'])
  const { app: appBasicInfo } = app
  return (
    <div
      className={cn(
        'group relative col-span-1 flex cursor-pointer flex-col overflow-hidden rounded-lg border-[0.5px] border-components-panel-border bg-components-panel-on-panel-item-bg pb-2 shadow-sm transition-all duration-200 ease-in-out hover:shadow-lg',
      )}
    >
      <div className="flex h-[66px] shrink-0 grow-0 items-center gap-3 px-[14px] pt-[14px] pb-3">
        <div className="relative shrink-0">
          <AppIcon size="large" icon={appBasicInfo} />
          <AppTypeIcon
            wrapperClassName="absolute -bottom-0.5 -inset-e-0.5 w-4 h-4 shadow-sm"
            className="h-3 w-3"
            type={appBasicInfo.mode}
          />
        </div>
        <div className="w-0 grow py-[1px]">
          <div className="flex items-center text-sm leading-5 font-semibold text-text-secondary">
            <div className="truncate" title={appBasicInfo.name}>
              {appBasicInfo.name}
            </div>
          </div>
          <div className="flex items-center text-[10px] leading-[18px] font-medium text-text-tertiary">
            {appBasicInfo.mode === 'advanced-chat' && (
              <div className="truncate">
                {t(($) => $['types.advanced'], { ns: 'app' }).toUpperCase()}
              </div>
            )}
            {appBasicInfo.mode === 'chat' && (
              <div className="truncate">
                {t(($) => $['types.chatbot'], { ns: 'app' }).toUpperCase()}
              </div>
            )}
            {appBasicInfo.mode === 'agent-chat' && (
              <div className="truncate">
                {t(($) => $['types.agent'], { ns: 'app' }).toUpperCase()}
              </div>
            )}
            {appBasicInfo.mode === 'workflow' && (
              <div className="truncate">
                {t(($) => $['types.workflow'], { ns: 'app' }).toUpperCase()}
              </div>
            )}
            {appBasicInfo.mode === 'completion' && (
              <div className="truncate">
                {t(($) => $['types.completion'], { ns: 'app' }).toUpperCase()}
              </div>
            )}
          </div>
        </div>
      </div>
      <div className="description-wrapper h-[90px] px-[14px] system-xs-regular text-text-tertiary">
        <div className="line-clamp-4 group-hover:line-clamp-2">{app.description}</div>
      </div>
      {isExplore && canCreate && (
        <div
          className={cn(
            'absolute inset-s-0 inset-e-0 bottom-0 flex bg-linear-to-t from-components-panel-gradient-2 from-[60.27%] to-transparent p-4 pt-8 opacity-0 transition-opacity group-hover:opacity-100 focus-within:opacity-100 [@media(hover:none)]:opacity-100',
          )}
        >
          <div className={cn('flex h-8 w-full items-center space-x-2')}>
            <Button variant="primary" size="sm" className="grow" onClick={onCreate}>
              <span aria-hidden className="me-1 i-ri-add-line size-4" />
              {/* Create new conversation button for installed app */}
              <span className="text-xs">
                {t(($) => $['appCard.newConversation'], { ns: 'extend' })}
              </span>
            </Button>
          </div>
        </div>
      )}
    </div>
  )
}

export default AppCard
