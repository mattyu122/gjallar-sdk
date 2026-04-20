import { describe, expect, it } from 'vitest'

import {
  RegistrationError,
  register,
  getRegistrationStatus,
} from '../src/registry'

function mockFetch(
  responder: (req: Request) => Response | Promise<Response>,
): typeof globalThis.fetch {
  return async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = new Request(input, init)
    return await responder(request)
  }
}

describe('register', () => {
  it('posts the card url + email and returns the parsed status', async () => {
    let capturedBody: string | undefined
    const fetchImpl = mockFetch(async (req) => {
      capturedBody = await req.text()
      return new Response(
        JSON.stringify({
          id: 'reg-123',
          status: 'pending_review',
          created_at: '2026-04-20T00:00:00Z',
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      )
    })
    const result = await register({
      cardUrl: 'https://a.example/.well-known/agenthub.json',
      contactEmail: 'ops@example.com',
      fetch: fetchImpl,
    })
    expect(result.id).toBe('reg-123')
    expect(result.status).toBe('pending_review')
    const parsed = JSON.parse(capturedBody ?? '{}') as Record<string, string>
    expect(parsed.agent_card_url).toBe('https://a.example/.well-known/agenthub.json')
    expect(parsed.contact_email).toBe('ops@example.com')
  })

  it('throws RegistrationError on 4xx', async () => {
    const fetchImpl = mockFetch(() =>
      new Response('bad card', { status: 400 }),
    )
    await expect(
      register({
        cardUrl: 'https://bad.example/card',
        contactEmail: 'ops@example.com',
        fetch: fetchImpl,
      }),
    ).rejects.toThrow(RegistrationError)
  })

  it('respects custom baseUrl', async () => {
    let capturedUrl: string | undefined
    const fetchImpl = mockFetch((req) => {
      capturedUrl = req.url
      return new Response(
        JSON.stringify({ id: 'x', status: 'pending_review' }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      )
    })
    await register({
      cardUrl: 'https://a.example/card',
      contactEmail: 'o@e.com',
      baseUrl: 'https://staging.agenthub.test/',
      fetch: fetchImpl,
    })
    expect(capturedUrl).toBe('https://staging.agenthub.test/api/v1/registry/apply')
  })
})

describe('getRegistrationStatus', () => {
  it('returns the current status of a registration', async () => {
    const fetchImpl = mockFetch(
      () =>
        new Response(
          JSON.stringify({ id: 'reg-1', status: 'active' }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
    )
    const result = await getRegistrationStatus({
      registrationId: 'reg-1',
      fetch: fetchImpl,
    })
    expect(result.status).toBe('active')
  })

  it('URL-encodes the registration id', async () => {
    let capturedUrl = ''
    const fetchImpl = mockFetch((req) => {
      capturedUrl = req.url
      return new Response(
        JSON.stringify({ id: 'reg/a b', status: 'pending_review' }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      )
    })
    await getRegistrationStatus({
      registrationId: 'reg/a b',
      baseUrl: 'https://example.com',
      fetch: fetchImpl,
    })
    expect(capturedUrl).toBe('https://example.com/api/v1/registry/status/reg%2Fa%20b')
  })
})
