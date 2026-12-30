import type { QueryKey } from '@tanstack/react-query'

// Never carry a policy or a member list over to a different user, workspace or app.
export function accessReadOptions(
  key: QueryKey,
  workspaceId: string,
  accountId?: string | null,
  appId?: string,
) {
  return {
    queryKey: [...key, { accountId, workspaceId, appId }],
    enabled: !!workspaceId && !!accountId && appId !== '',
    retry: false,
    gcTime: 0,
    staleTime: 0,
    meta: { errorToast: false as const },
    context: { silent: true },
  }
}

export function matchesResource(
  workspaceId: string,
  receivedWorkspaceId: string,
  appId?: string,
  receivedAppId?: string,
) {
  return !!workspaceId && workspaceId === receivedWorkspaceId && appId === receivedAppId
}

// Names are not unique. Expose a short suffix only when needed to tell two choices apart.
export function displayNames(entries: [string, string][]) {
  const counts = new Map<string, number>()
  for (const [, name] of entries) counts.set(name, (counts.get(name) ?? 0) + 1)
  return Object.fromEntries(
    entries.map(([id, name]) => [
      id,
      name && counts.get(name) === 1 ? name : `${name} · …${id.slice(-6)}`,
    ]),
  )
}
