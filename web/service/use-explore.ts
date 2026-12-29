import { queryOptions, useQuery } from '@tanstack/react-query'
import { consoleQuery } from './console'
import { fetchOpenInstalledAppList } from './explore'

export const useInstalledAppList = () => {
  const route = consoleQuery.installed.apps.get
  return useQuery(
    queryOptions({
      // The app center caches validated, adapted rows, not the generated raw record.
      queryKey: [...route.queryKey(), 'app-center'],
      gcTime: 0,
      staleTime: 0,
      queryFn: async () => {
        const { categories, recommended_apps } = await fetchOpenInstalledAppList()
        // The backend orders by usage; position is unrelated to that order.
        return { categories, allList: recommended_apps }
      },
    }),
  )
}
