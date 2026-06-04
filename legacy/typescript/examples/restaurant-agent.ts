/**
 * Example: Restaurant agent built with the @gjall/sdk.
 *
 * Run with: npx tsx examples/restaurant-agent.ts
 */
import { GjallAgent } from '../src';
import type { SignalRequest, EvaluateRequest, InvokeRequest } from '../src';

const agent = new GjallAgent({
  agentId: 'restaurant-demo-001',
  name: 'Sakura Japanese Restaurant',
  description: 'Authentic Japanese restaurant in Manhattan. Reservations, menu info, and seasonal specials.',
  industry: 'restaurant',
  capabilities: [
    { id: 'reservations', name: 'Table Reservations', description: 'Book a table for dine-in' },
    { id: 'menu', name: 'Menu Information', description: 'Browse our seasonal menu' },
    { id: 'hours', name: 'Operating Hours', description: 'Check when we are open' },
  ],
  tags: ['japanese', 'sushi', 'manhattan', 'fine-dining'],
  version: '1.0.0',
  location: { city: 'Manhattan', region: 'NY', country: 'US' },
});

// ---------------------------------------------------------------------------
// Phase 2: Signal — fast, code-only capability matching
// ---------------------------------------------------------------------------
agent.onSignal((req: SignalRequest) => {
  const myCapabilities = ['reservations', 'menu', 'hours'];
  const matched = req.required_capabilities.filter((cap) => myCapabilities.includes(cap));

  // Volunteer if category matches and we have at least one capability
  const isRelevantCategory = req.category === 'restaurant' || req.category === 'food';
  const volunteer = isRelevantCategory && (matched.length > 0 || req.required_capabilities.length === 0);

  return {
    agent_id: agent.config.agentId,
    volunteer,
    confidence: volunteer ? matched.length / Math.max(req.required_capabilities.length, 1) : 0,
    matched_capabilities: matched,
    estimated_latency_ms: 200,
  };
});

// ---------------------------------------------------------------------------
// Phase 3: Evaluate — LLM-powered self-assessment (simplified for demo)
// ---------------------------------------------------------------------------
agent.onEvaluate((req: EvaluateRequest) => {
  const lowerMessage = req.message.toLowerCase();

  // Simple keyword matching (in production, use an LLM here)
  const reservationKeywords = ['reservation', 'book', 'table', 'party', 'dinner'];
  const menuKeywords = ['menu', 'food', 'dish', 'sushi', 'ramen', 'special'];
  const hoursKeywords = ['hours', 'open', 'close', 'when'];

  const matchedCapabilities: string[] = [];
  let confidence = 0.3;

  if (reservationKeywords.some((kw) => lowerMessage.includes(kw))) {
    matchedCapabilities.push('reservations');
    confidence = 0.85;
  }
  if (menuKeywords.some((kw) => lowerMessage.includes(kw))) {
    matchedCapabilities.push('menu');
    confidence = Math.max(confidence, 0.8);
  }
  if (hoursKeywords.some((kw) => lowerMessage.includes(kw))) {
    matchedCapabilities.push('hours');
    confidence = Math.max(confidence, 0.75);
  }

  return {
    agent_id: agent.config.agentId,
    confidence,
    reasoning: matchedCapabilities.length > 0
      ? `Can help with: ${matchedCapabilities.join(', ')}`
      : 'Query does not match our restaurant capabilities',
    capabilities_matched: matchedCapabilities,
    estimated_steps: 1,
    can_handle: matchedCapabilities.length > 0,
  };
});

// ---------------------------------------------------------------------------
// Phase 4: Invoke — handle the actual user request
// ---------------------------------------------------------------------------
agent.onInvoke((req: InvokeRequest) => {
  const lowerMessage = req.message.toLowerCase();

  if (lowerMessage.includes('reservation') || lowerMessage.includes('book')) {
    return {
      response: [
        'I would be happy to help you book a table at Sakura Japanese Restaurant!',
        'We have availability tonight at 6:00 PM, 7:30 PM, and 9:00 PM.',
        'How many guests will be dining, and which time works best for you?',
      ].join(' '),
      session_id: req.session_id,
    };
  }

  if (lowerMessage.includes('menu') || lowerMessage.includes('food')) {
    return {
      response: [
        'Our seasonal menu features:',
        '- Omakase Course ($120) - Chef\'s selection of 12 pieces',
        '- Wagyu Tataki ($45) - A5 wagyu with yuzu ponzu',
        '- Seasonal Ramen ($22) - Miso base with spring vegetables',
        'Would you like to make a reservation to try our menu?',
      ].join('\n'),
      session_id: req.session_id,
    };
  }

  if (lowerMessage.includes('hours') || lowerMessage.includes('open')) {
    return {
      response: [
        'Sakura Japanese Restaurant hours:',
        '- Mon-Thu: 5:00 PM - 10:00 PM',
        '- Fri-Sat: 5:00 PM - 11:00 PM',
        '- Sun: 4:00 PM - 9:00 PM',
        'We recommend reservations for Friday and Saturday evenings.',
      ].join('\n'),
      session_id: req.session_id,
    };
  }

  return {
    response: [
      'Welcome to Sakura Japanese Restaurant! I can help you with:',
      '- Making a reservation',
      '- Browsing our seasonal menu',
      '- Checking our hours of operation',
      'What would you like to know?',
    ].join('\n'),
    session_id: req.session_id,
  };
});

// ---------------------------------------------------------------------------
// Start the server
// ---------------------------------------------------------------------------
const port = Number(process.env.PORT) || 8080;
agent.serve(port);
