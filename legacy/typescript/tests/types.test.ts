import { describe, expect, it } from 'vitest'

import type {
  AgentConfig,
  Capability,
  EvaluateResponse,
  SignalResponse,
} from '../src/types'

// These "tests" are mostly compile-time assertions — if the types drift the
// file fails to typecheck. Any runtime checks confirm that optional fields
// really are optional and defaults make sense for the common cases.

describe('AgentConfig shape', () => {
  it('accepts a minimally-populated config', () => {
    const cfg: AgentConfig = {
      agentId: 'a1',
      name: 'Test',
      description: 'd',
      capabilities: [],
      handlers: {
        signal: async () => ({
          agentId: 'a1',
          volunteer: false,
          confidence: 0,
          matchedCapabilities: [],
        }),
        evaluate: async () => ({
          agentId: 'a1',
          confidence: 0.5,
          reasoning: '',
          capabilitiesMatched: [],
          estimatedSteps: 1,
        }),
        invoke: async () => ({ taskId: 't1', response: 'ok' }),
      },
    }
    expect(cfg.agentId).toBe('a1')
  })

  it('allows capabilities to omit description and tags', () => {
    const cap: Capability = { id: 'c1', name: 'Cap' }
    expect(cap.description).toBeUndefined()
    expect(cap.tags).toBeUndefined()
  })
})

describe('SignalResponse / EvaluateResponse shape', () => {
  it('requires matchedCapabilities on SignalResponse', () => {
    const resp: SignalResponse = {
      agentId: 'a1',
      volunteer: true,
      confidence: 0.8,
      matchedCapabilities: ['booking'],
    }
    expect(resp.matchedCapabilities).toContain('booking')
  })

  it('requires capabilitiesMatched on EvaluateResponse', () => {
    const resp: EvaluateResponse = {
      agentId: 'a1',
      confidence: 0.75,
      reasoning: 'covers the task',
      capabilitiesMatched: ['booking'],
      estimatedSteps: 2,
    }
    expect(resp.estimatedSteps).toBe(2)
  })
})
