import { Suspense } from 'react'
import { useParams } from 'react-router'
import { LoadingPlaceholder } from '@/app/components/base/loading-placeholder'
import OverviewView from '../overview/view'

const Overview = () => {
  const { appId = '' } = useParams<{ appId: string }>()

  return (
    <Suspense fallback={<LoadingPlaceholder className="h-full" />}>
      <OverviewView account appId={appId} />
    </Suspense>
  )
}

export default Overview
