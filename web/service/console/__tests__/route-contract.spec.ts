import type { AnyContractRouter } from '@orpc/contract'
import { consoleRouterContract } from '@dify/contracts/console'
import { createORPCClient } from '@orpc/client'
import { isContractProcedure } from '@orpc/contract'
import { consoleClient } from '@/service/console'
import { createBrowserLink } from '../browser'

const { request } = vi.hoisted(() => ({
  request: vi.fn<(url: string, init: RequestInit, options: { request: Request }) => unknown>(),
}))
vi.mock('@/service/base', () => ({ request }))

function procedures(router: AnyContractRouter, path: string[] = []): [string[], string, string][] {
  if (isContractProcedure(router))
    return [[path, router['~orpc'].route.path ?? '', router['~orpc'].route.method ?? 'POST']]
  return Object.entries(router).flatMap(([member, child]) => procedures(child, [...path, member]))
}

const member = (root: unknown, path: string[]) =>
  path.reduce<unknown>((node, key) => (node as Record<string, unknown>)[key], root)

async function sentRequest(client: unknown, path: string[], input: object) {
  const sent: Request[] = []
  function capture(outgoing: Request) {
    sent.push(outgoing)
    return new URL(outgoing.url).pathname.endsWith('/login_config_bootstrap')
      ? Response.json({ ok: true, token: 'test-token' })
      : new Response(null, { status: 204 })
  }
  request.mockImplementation((_url, _init, { request }) => capture(request))
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) =>
    capture(new Request(input, init)),
  )
  const options = { context: { beforeCasdoorResultRequest: () => {} } }
  await (member(client, path) as (input: object, options: object) => Promise<unknown>)(
    input,
    options,
  )
  expect(sent.length).toBeGreaterThan(0)
  return Promise.all(
    sent.map(async (outgoing) => ({
      body: await outgoing.text(),
      headers: [...outgoing.headers],
      method: outgoing.method,
      url: outgoing.url,
    })),
  )
}

describe('Console client', () => {
  afterEach(() => vi.restoreAllMocks())

  // Fails when the route table is out of date. Run `gen-console-routes` in packages/contracts.
  const contractClient = createORPCClient(createBrowserLink(consoleRouterContract))
  const all = procedures(consoleRouterContract)

  it('sends the contract request for every operation', async () => {
    expect(all.length).toBeGreaterThan(1000)
    for (const [path, route, method] of all) {
      const params = Object.fromEntries(
        [...route.matchAll(/\{([^}]+)\}/g)].map(([, name]) => [name, `${name} a/b`]),
      )
      const input = {
        params,
        query: ['/auth/casdoor/logout/retry', '/auth/casdoor/session'].includes(route)
          ? {}
          : { ids: ['1', '2'], keyword: 'a&b', page: 1 },
        headers: { 'x-test': 'value' },
        ...(method !== 'HEAD' &&
          method !== 'GET' && { body: { name: 'value', nested: { list: [1, null] } } }),
      }
      const expected = await sentRequest(contractClient, path, input)
      expect(await sentRequest(consoleClient, path, input), path.join('.')).toEqual(expected)
    }
  })
})
