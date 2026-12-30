import type { MutationFunctionContext } from '@tanstack/react-query'
import type { ConsolePolicies, ConsoleQuery } from './types'
import { invalidateQueryKeys } from '@/service/query-invalidation'

export function resourceAccessExtendPolicies(
  query: ConsoleQuery,
): ConsolePolicies['resourceAccessExtend'] {
  const transient = { gcTime: 0, networkMode: 'always', retry: false } as const
  const save = {
    mutationOptions: {
      ...transient,
      meta: { alsoInvalidate: ['apps', 'installedApps', 'installed.apps'] },
      onSuccess: (
        _data: unknown,
        _variables: unknown,
        _result: unknown,
        { client }: MutationFunctionContext,
      ) =>
        invalidateQueryKeys(client, [
          query.resourceAccessExtend.apps.byAppId.get.key(),
          query.resourceAccessExtend.review.get.key(),
          query.resourceAccessExtend.audit.get.key(),
        ]),
    },
  }
  return {
    apps: {
      byAppId: {
        preview: { post: { mutationOptions: transient } },
        put: save,
        restore: { post: save },
      },
    },
  }
}
