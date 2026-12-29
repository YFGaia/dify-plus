// happy-dom omits cache and keepalive. Preserve the transport's options across copies
// without changing the prototype used by fetch clients for instanceof checks.
export const TestRequest = new Proxy(Request, {
  construct(RequestConstructor, [input, init]: ConstructorParameters<typeof Request>) {
    const request = new RequestConstructor(input, init)
    if (request.cache === undefined)
      Object.defineProperty(request, 'cache', {
        value:
          init?.cache ??
          (input instanceof RequestConstructor ? input.cache : undefined) ??
          'default',
      })
    if (request.keepalive === undefined)
      Object.defineProperty(request, 'keepalive', {
        value:
          init?.keepalive ??
          (input instanceof RequestConstructor ? input.keepalive : undefined) ??
          false,
      })
    return request
  },
})
