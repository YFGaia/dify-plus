import type { ClientLink } from '@orpc/client'
import type { AnyContractRouter } from '@orpc/contract'
import type { ConsoleClient, ConsoleClientContext } from './index'
import type { OnUploadProgress } from '@/service/xhr-fetch'
import { createORPCClient, onError } from '@orpc/client'
import { OpenAPILink } from '@orpc/openapi-client/fetch'
import { API_PREFIX } from '@/config'
// oxlint-disable-next-line no-restricted-imports -- The Console HTTP adapter must preserve existing auth refresh, CSRF, and error handling.
import { request } from '@/service/base'
import { reportClientError } from '@/service/client-error'
import { markErrorHandled } from '@/service/handled-error'
import { validateDefinedErrors } from './defined-errors'
import { normalizeConsoleOpenAPIURL } from './openapi-url'
import { consoleRouteContract, loadRouteErrors } from './route-contract'

function publicCasdoorOperation(path: readonly string[]) {
  if (
    path.length === 4 &&
    path[0] === 'auth' &&
    path[1] === 'casdoor' &&
    path[3] === 'get' &&
    (path[2] === 'result' || path[2] === 'display')
  )
    return path[2]
}

function privateCasdoorIdentityOperation(path: readonly string[]) {
  return (
    path[0] === 'account' &&
    path[1] === 'casdoorIdentity' &&
    ((path.length === 3 && path[2] === 'get') ||
      (path.length === 4 &&
        ((path[2] === 'actions' && path[3] === 'get') ||
          (['link', 'reauthenticate', 'unlink'].includes(path[2]!) && path[3] === 'post'))))
  )
}

function privateCasdoorSessionOperation(path: readonly string[]) {
  return (
    path.length === 4 &&
    path[0] === 'auth' &&
    path[1] === 'casdoor' &&
    path[2] === 'session' &&
    path[3] === 'get'
  )
}

function anonymousRPLogoutOperation(path: readonly string[]) {
  return path.length === 5 && path.join('/') === 'auth/casdoor/logout/retry/post'
}

function privateRPDiagnosticOperation(path: readonly string[]) {
  return (
    path.length === 5 &&
    path[0] === 'systemManageExtend' &&
    path[1] === 'integration' &&
    path[2] === 'casdoor' &&
    ((path[3] === 'rpLogoutStatus' && path[4] === 'get') ||
      (path[3] === 'testRpLogout' && path[4] === 'post'))
  )
}

function privateCasdoorLocalMembershipOperation(path: readonly string[]) {
  return (
    path[0] === 'systemManageExtend' &&
    path[1] === 'integration' &&
    path[2] === 'casdoor' &&
    path[3] === 'localMembership' &&
    ((path.length === 5 && path[4] === 'get') ||
      (path.length === 6 &&
        ((path[4] === 'targets' && path[5] === 'get') ||
          (['review', 'release', 'adopt'].includes(path[4]!) && path[5] === 'post'))))
  )
}

type ConsoleTransportOptions = {
  silent?: boolean
  handleUnauthorizedLocally?: boolean
  onUploadProgress?: OnUploadProgress
  timeout?: false
}

/** Sends a same-origin request using the Console CSRF, refresh-token, and error transport. */
export function fetchWithConsoleSession(
  input: Request,
  init?: RequestInit,
  options?: ConsoleTransportOptions,
): Promise<Response> {
  return request<Response>(input.url, init, {
    fetchCompat: true,
    request: input,
    silent: options?.silent,
    handleUnauthorizedLocally: options?.handleUnauthorizedLocally,
    onUploadProgress: options?.onUploadProgress,
    timeout: options?.timeout,
  })
}

export const consoleBrowserLink = createBrowserLink(consoleRouteContract, loadRouteErrors)
const bootstrapClient =
  createORPCClient<Pick<ConsoleClient, 'loginConfigBootstrap'>>(consoleBrowserLink)

export function createBrowserLink(
  contract: AnyContractRouter,
  errors: Parameters<typeof validateDefinedErrors>[0] = contract,
): ClientLink<ConsoleClientContext> {
  return new OpenAPILink<ConsoleClientContext>(contract, {
    url: () => new URL(API_PREFIX, window.location.origin),
    fetch: async (input, init, options, path) => {
      let requestInit: RequestInit = options.context.keepalive ? { ...init, keepalive: true } : init
      const normalizedURL = normalizeConsoleOpenAPIURL(input.url)
      let normalizedRequest =
        normalizedURL === input.url ? input : new Request(normalizedURL, input)
      const casdoorOperation = publicCasdoorOperation(path)
      const dingtalkDisplay = path.length === 4 && path.join('/') === 'auth/dingtalk/display/get'
      if (anonymousRPLogoutOperation(path)) {
        const prefix = new URL(API_PREFIX, window.location.origin)
        const target = new URL(normalizedRequest.url)
        if (
          normalizedRequest.method !== 'POST' ||
          target.origin !== prefix.origin ||
          target.pathname !== `${prefix.pathname.replace(/\/$/, '')}/auth/casdoor/logout/retry` ||
          target.search ||
          target.hash
        )
          throw new Error('Logout continuation unavailable.')
        // Anonymous continuation never invokes the old refresh/login recovery.
        // oxlint-disable-next-line no-restricted-properties -- Anonymous sign-in and logout must not enter Console session recovery.
        const response = await globalThis.fetch(
          new Request(normalizedRequest, {
            ...requestInit,
            credentials: 'include',
            cache: 'no-store',
            redirect: 'error',
          }),
        )
        if (response.status >= 300 && response.status < 400)
          throw new Error('Unexpected logout continuation redirect.')
        return response
      }
      if (casdoorOperation || dingtalkDisplay) {
        const provider = dingtalkDisplay ? 'dingtalk' : 'casdoor'
        const operation = dingtalkDisplay ? 'display' : casdoorOperation
        const prefix = new URL(API_PREFIX, window.location.origin)
        const target = new URL(normalizedRequest.url)
        if (
          normalizedRequest.method !== 'GET' ||
          target.origin !== prefix.origin ||
          target.pathname !== `${prefix.pathname.replace(/\/$/, '')}/auth/${provider}/${operation}`
        )
          throw new Error('Invalid public sign-in request.')
        const dispatchRequest = new Request(normalizedRequest, {
          ...requestInit,
          credentials: 'include',
          cache: 'no-store',
          redirect: 'error',
        })
        if (casdoorOperation === 'result') {
          const beforeRequest = options.context.beforeCasdoorResultRequest
          if (!beforeRequest) throw new Error('Sign-in result request is no longer available.')
          // The owner checks its live URL and removes the handoff immediately before dispatch.
          beforeRequest()
        }
        // oxlint-disable-next-line no-restricted-properties -- Anonymous sign-in and logout must not enter Console session recovery.
        const response = await globalThis.fetch(dispatchRequest)
        if (response.status >= 300 && response.status < 400)
          throw new Error('Unexpected public sign-in redirect.')
        return response
      }
      if (path[0] === 'systemManageExtend') requestInit = { ...requestInit, cache: 'no-store' }
      if (path[0] === 'loginConfigBootstrap' || path[0] === 'loginConfig')
        requestInit = {
          ...requestInit,
          credentials: 'include',
          cache: 'no-store',
          redirect: 'error',
        }
      if (path[0] === 'loginConfig') {
        // Keep the token local to this request: no account switch or SSR request can reuse it.
        const { zGetLoginConfigBootstrapResponse } =
          await import('@dify/contracts/api/console/login-config-bootstrap/zod.gen')
        const bootstrap = zGetLoginConfigBootstrapResponse.parse(
          await bootstrapClient.loginConfigBootstrap.get(undefined, options),
        )
        if (!bootstrap.ok || !bootstrap.token)
          throw new Error('Login configuration bootstrap failed.')
        const headers = new Headers(normalizedRequest.headers)
        headers.set('X-Login-Config-Token', bootstrap.token)
        normalizedRequest = new Request(normalizedRequest, {
          headers,
        })
      }
      const privateCasdoorIdentity = privateCasdoorIdentityOperation(path)
      const privateCasdoorSession = privateCasdoorSessionOperation(path)
      const privateLocalMembership = privateCasdoorLocalMembershipOperation(path)
      const privateRPDiagnostic = privateRPDiagnosticOperation(path)
      if (privateRPDiagnostic) {
        const prefix = new URL(API_PREFIX, window.location.origin)
        const target = new URL(normalizedRequest.url)
        const isRead = path[3] === 'rpLogoutStatus'
        if (
          normalizedRequest.method !== (isRead ? 'GET' : 'POST') ||
          target.origin !== prefix.origin ||
          target.hash ||
          target.pathname !==
            `${prefix.pathname.replace(/\/$/, '')}/system-manage-extend/integration/casdoor/${isRead ? 'rp-logout-status' : 'test-rp-logout'}`
        )
          throw new Error('Logout diagnostic unavailable.')
        requestInit = { ...requestInit, cache: 'no-store' }
      }
      if (privateLocalMembership) {
        const prefix = new URL(API_PREFIX, window.location.origin)
        const target = new URL(normalizedRequest.url)
        const suffix = path.length === 5 ? '' : `/${path[4]}`
        if (
          normalizedRequest.method !== (path.at(-1) === 'get' ? 'GET' : 'POST') ||
          target.origin !== prefix.origin ||
          target.pathname !==
            `${prefix.pathname.replace(/\/$/, '')}/system-manage-extend/integration/casdoor/local-membership${suffix}` ||
          target.hash !== ''
        )
          throw new Error('Invalid local membership request.')
        requestInit = { ...requestInit, cache: 'no-store' }
      }
      if (privateCasdoorSession) {
        const prefix = new URL(API_PREFIX, window.location.origin)
        const target = new URL(normalizedRequest.url)
        if (
          normalizedRequest.method !== 'GET' ||
          target.origin !== prefix.origin ||
          target.pathname !== `${prefix.pathname.replace(/\/$/, '')}/auth/casdoor/session` ||
          target.search !== '' ||
          target.hash !== ''
        )
          throw new Error('Invalid session source request.')
        requestInit = { ...requestInit, cache: 'no-store' }
      }
      if (privateCasdoorIdentity) {
        const prefix = new URL(API_PREFIX, window.location.origin)
        const target = new URL(normalizedRequest.url)
        const suffix = path.length === 3 ? '' : `/${path[2]}`
        if (
          normalizedRequest.method !== (path.at(-1) === 'get' ? 'GET' : 'POST') ||
          target.origin !== prefix.origin ||
          target.pathname !==
            `${prefix.pathname.replace(/\/$/, '')}/account/casdoor-identity${suffix}`
        )
          throw new Error('Invalid account identity request.')
        requestInit = { ...requestInit, cache: 'no-store' }
      }
      const response = await fetchWithConsoleSession(normalizedRequest, requestInit, {
        silent:
          privateCasdoorIdentity ||
          privateCasdoorSession ||
          privateLocalMembership ||
          privateRPDiagnostic ||
          options.context.silent,
        handleUnauthorizedLocally: options.context.handleUnauthorizedLocally,
        onUploadProgress: options.context.onUploadProgress,
        timeout: options.context.stream ? false : undefined,
      })
      options.context.onResponseHeaders?.(response.headers)
      if (options.context.onRawResponse) {
        options.context.onRawResponse(response)
        return new Response(null, { status: 204 })
      }
      return response
    },
    interceptors: [
      onError((error, { path, context }) => {
        if (
          publicCasdoorOperation(path) ||
          privateCasdoorIdentityOperation(path) ||
          privateCasdoorSessionOperation(path) ||
          privateCasdoorLocalMembershipOperation(path) ||
          privateRPDiagnosticOperation(path) ||
          anonymousRPLogoutOperation(path) ||
          path[0] === 'loginConfig' ||
          path[0] === 'loginConfigBootstrap' ||
          path.join('/') === 'auth/dingtalk/display/get'
        ) {
          markErrorHandled(error)
          return
        }
        if (context.silent) markErrorHandled(error)
        if (path[0] === 'systemManageExtend') {
          // The error cause may include the original request with an integration secret.
          reportClientError(new Error('System management request failed.'))
          return
        }
        reportClientError(error)
      }),
      validateDefinedErrors(errors),
    ],
  })
}
