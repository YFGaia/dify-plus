import type { ReactNode } from 'react'
import { cn } from '@langgenius/dify-ui/cn'
import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { Link, useLocation } from 'react-router'
import { systemFeaturesQueryOptions } from '@/features/system-features/client'
import { useSystemManagementAccess } from '@/features/system-management/access'
import { RouteOutlet } from '../../helpers'

type MenuItemType = {
  key: string
  label: string
  href: string
}

const SystemManageLayout = ({ children }: { children: ReactNode }) => {
  const { t } = useTranslation(['extend'])
  const { canManageSystem, isPending, workspaceId, accountId } = useSystemManagementAccess()
  const { data: features } = useQuery({ ...systemFeaturesQueryOptions(), enabled: canManageSystem })
  const { pathname } = useLocation()
  if (isPending) return null

  // Reject direct routes before mounting any privileged child.
  if (!canManageSystem) {
    return (
      <div className="flex h-full items-center justify-center">
        <div role="alert" className="text-center text-text-tertiary">
          {t(($) => $['systemManage.common.noPermission'], { ns: 'extend' })}
        </div>
      </div>
    )
  }

  const menuItems: MenuItemType[] = [
    {
      key: 'system-integration',
      label: t(($) => $['systemManage.menu.integration'], { ns: 'extend' }),
      href: '/system-manage-extend/system-integration',
    },
    {
      key: 'quota-management',
      label: t(($) => $['systemManage.menu.quota'], { ns: 'extend' }),
      href: '/system-manage-extend/quota-management',
    },
    {
      key: 'code-execution-control',
      label: t(($) => $['systemManage.menu.codeExecutionControl'], { ns: 'extend' }),
      href: '/system-manage-extend/code-execution-control',
    },
  ]

  if (features?.deployment_edition === 'COMMUNITY') {
    menuItems.push({
      key: 'workspaces',
      label: t(($) => $['systemManage.menu.workspaces'], { ns: 'extend' }),
      href: '/system-manage-extend/workspaces',
    })
  }

  return (
    <div
      key={`${accountId}:${workspaceId}`}
      className="flex h-full flex-col overflow-hidden md:flex-row"
    >
      {/* 左侧菜单 */}
      <div className="flex shrink-0 flex-col border-b border-divider-subtle bg-background-default-subtle px-3 py-2 md:w-55 md:border-e md:border-b-0 md:py-4">
        <h2 className="mb-1 px-3 text-base font-semibold text-text-primary md:mb-4">
          {t(($) => $['systemManage.title'], { ns: 'extend' })}
        </h2>
        <nav
          aria-label={t(($) => $['systemManage.title'], { ns: 'extend' })}
          className="flex gap-0.5 overflow-x-auto md:flex-col"
        >
          {menuItems.map((item) => (
            <Link
              key={item.key}
              to={item.href}
              aria-current={pathname === item.href ? 'page' : undefined}
              className={cn(
                'shrink-0 rounded-lg px-3 py-2 text-sm whitespace-nowrap -outline-offset-2 outline-state-accent-solid transition-colors focus-visible:outline-2 md:whitespace-normal',
                pathname === item.href
                  ? 'bg-state-accent-active font-medium text-text-accent'
                  : 'text-text-secondary hover:bg-state-base-hover',
              )}
            >
              {item.label}
            </Link>
          ))}
        </nav>
      </div>

      {/* 右侧内容区 */}
      <div className="min-w-0 flex-1 overflow-y-auto bg-background-body p-3 md:p-6">{children}</div>
    </div>
  )
}

export function Component() {
  return (
    <SystemManageLayout>
      <RouteOutlet />
    </SystemManageLayout>
  )
}

export default SystemManageLayout
