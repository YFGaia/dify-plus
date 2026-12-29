import { useSuspenseQuery } from '@tanstack/react-query'
import { useAtomValue } from 'jotai'
import { useMemo } from 'react'
import { TracingConfiguration } from '@/app/components/app/tracing/configuration'
import { permissionContextAtom } from '@/context/permission-state'
import { consoleQuery } from '@/service/console'
import { getAppACLCapabilities } from '@/utils/permission'
import ChartView from './chart-view'

type OverviewViewProps = {
  appId: string
  account?: boolean
}

const OverviewView = ({ appId, account }: OverviewViewProps) => {
  const { data: appDetail } = useSuspenseQuery(
    consoleQuery.apps.byAppId.get.queryOptions({
      input: { params: { app_id: appId } },
    }),
  )
  const permissionContext = useAtomValue(permissionContextAtom)
  const appACLCapabilities = useMemo(
    () => getAppACLCapabilities(appDetail, permissionContext),
    [appDetail, permissionContext],
  )

  if (!appACLCapabilities.canMonitor) return null

  return (
    <ChartView
      appId={appId}
      appMode={appDetail.mode}
      account={account}
      headerRight={
        !account && appACLCapabilities.canConfigureTracing ? (
          <TracingConfiguration
            resource={{ kind: 'app', appId, mode: appDetail.mode }}
            readOnly={false}
          />
        ) : null
      }
    />
  )
}

export default OverviewView
