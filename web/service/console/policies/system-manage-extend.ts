import type { MutationFunctionContext, QueryKey } from '@tanstack/react-query'
import type { ConsolePolicies, ConsoleQuery } from './types'
import { invalidateQueryKeys } from '@/service/query-invalidation'

// Inputs can contain secrets and one-time credentials. Never queue them offline or replay them.
// Management domains share one root, so only refresh the affected reads, never a permission probe.
const transient = {
  gcTime: 0,
  networkMode: 'always',
  retry: false,
  meta: { invalidate: false },
} as const
const command = { mutationOptions: transient }

function refreshAfterSuccess(keys: () => QueryKey[]) {
  return {
    mutationOptions: {
      ...transient,
      onSuccess: (
        _data: unknown,
        _variables: unknown,
        _result: unknown,
        { client }: MutationFunctionContext,
      ) => invalidateQueryKeys(client, keys()),
    },
  }
}

export function systemManageExtendPolicies(
  query: ConsoleQuery,
): ConsolePolicies['systemManageExtend'] {
  const saveDraft = refreshAfterSuccess(() => [
    query.systemManageExtend.integration.casdoor.get.key(),
    query.systemManageExtend.integration.casdoor.validate.post.key(),
  ])
  const publishCasdoor = refreshAfterSuccess(() => [
    query.systemManageExtend.integration.casdoor.get.key(),
    query.auth.casdoor.display.get.key(),
    query.loginConfig.get.key(),
  ])
  // The configuration owner explicitly reloads its form after saving or completing registration.
  const publishDingTalk = refreshAfterSuccess(() => [
    query.auth.dingtalk.display.get.key(),
    query.loginConfig.get.key(),
  ])
  const updateControl = refreshAfterSuccess(() => [
    query.systemManageExtend.codeExecutionControl.get.key(),
  ])
  const updateTokens = refreshAfterSuccess(() => [query.systemManageExtend.forwardTokens.get.key()])

  const managed = () => query.systemManageExtend.workspaces.byWorkspaceId
  const credentialChange = refreshAfterSuccess(() => [
    managed().credentialGrants.get.key(),
    managed().auditLogs.get.key(),
    managed().exitReview.get.key(),
  ])
  const transition = refreshAfterSuccess(() => [
    query.workspaces.get.key(),
    query.systemManageExtend.workspaces.get.key(),
    managed().exitReview.get.key(),
    managed().auditLogs.get.key(),
    managed().credentialGrants.get.key(),
    managed().resources.get.key(),
  ])
  return {
    workspaces: {
      post: refreshAfterSuccess(() => [
        query.workspaces.get.key(),
        query.systemManageExtend.workspaces.get.key(),
      ]),
      byWorkspaceId: {
        credentialGrants: {
          post: credentialChange,
          byGrantId: { delete: credentialChange },
        },
        exit: { post: transition },
        recover: { post: transition },
        resources: {
          put: refreshAfterSuccess(() => [
            managed().resources.get.key(),
            query.workspaces.current.plugin.permission.fetch.get.key(),
            managed().auditLogs.get.key(),
          ]),
        },
        budget: {
          put: refreshAfterSuccess(() => [
            managed().budget.get.key(),
            managed().auditLogs.get.key(),
          ]),
        },
        patch: refreshAfterSuccess(() => [
          query.workspaces.get.key(),
          query.workspaces.current.summary.get.key(),
          query.workspaces.current.permission.get.key(),
          managed().members.get.key(),
          managed().auditLogs.get.key(),
          managed().credentialGrants.get.key(),
          managed().exitReview.get.key(),
          query.systemManageExtend.workspaces.get.key(),
        ]),
        transferOwner: {
          post: refreshAfterSuccess(() => [
            query.workspaces.get.key(),
            query.systemManageExtend.workspaces.get.key(),
            managed().members.get.key(),
            managed().auditLogs.get.key(),
            managed().exitReview.get.key(),
          ]),
        },
        members: {
          post: refreshAfterSuccess(() => [
            query.systemManageExtend.workspaces.get.key(),
            managed().members.get.key(),
            managed().auditLogs.get.key(),
            managed().exitReview.get.key(),
          ]),
        },
      },
    },
    codeExecutionControl: { post: updateControl, byRecordId: { delete: updateControl } },
    forwardTokens: { post: updateTokens, bySeq: { delete: updateTokens } },
    quotaManagement: {
      set: {
        post: refreshAfterSuccess(() => [
          query.systemManageExtend.quotaManagement.get.key(),
          query.account.profile.get.key(),
        ]),
      },
    },
    integration: {
      oauth2: {
        post: refreshAfterSuccess(() => [
          query.systemManageExtend.integration.oauth2.get.key(),
          query.loginConfig.get.key(),
        ]),
        test: { post: command },
      },
      emailApi: { test: { post: command } },
      dingtalk: {
        post: publishDingTalk,
        enable: { post: publishDingTalk },
        disable: { post: publishDingTalk },
        diagnostics: { post: command },
        testCallback: { post: command },
        registration: {
          start: { post: command },
          poll: { post: command },
          byTransactionId: { delete: command },
        },
      },
      casdoor: {
        put: saveDraft,
        clearSecret: { post: saveDraft },
        activate: { post: publishCasdoor },
        disable: { post: publishCasdoor },
        testLogin: { post: command },
        testReauth: { post: command },
        testRpLogout: { post: command },
        validate: {
          post: {
            mutationOptions: {
              ...transient,
              // Even a failed validation may persist a summary without changing the draft ETag.
              onSettled: (_data, _error, _variables, _result, { client }) =>
                invalidateQueryKeys(client, [
                  query.systemManageExtend.integration.casdoor.get.key(),
                ]),
            },
          },
        },
        resetNamespace: {
          review: { post: command },
          post: {
            mutationOptions: {
              ...transient,
              onSettled: (_data, _error, _variables, _result, { client }) =>
                invalidateQueryKeys(client, [
                  query.systemManageExtend.integration.casdoor.get.key(),
                  query.auth.casdoor.display.get.key(),
                  query.systemManageExtend.integration.casdoor.localMembership.key(),
                  query.systemManageExtend.integration.casdoor.sync.retryTargets.get.key(),
                  query.account.casdoorIdentity.get.key(),
                  query.account.casdoorIdentity.actions.get.key(),
                  query.auth.casdoor.session.get.key(),
                ]),
            },
          },
        },
        sync: {
          retryTargets: {
            get: {
              queryOptions: { retry: false, staleTime: 0, gcTime: 0, context: { silent: true } },
            },
          },
          retry: {
            post: {
              mutationOptions: {
                ...transient,
                onSettled: (_data, _error, _variables, _result, { client }) =>
                  invalidateQueryKeys(client, [
                    query.systemManageExtend.integration.casdoor.sync.retryTargets.get.key(),
                    query.account.casdoorIdentity.get.key(),
                    query.account.casdoorIdentity.actions.get.key(),
                    query.account.profile.get.key(),
                  ]),
              },
            },
          },
        },
      },
    },
  }
}
