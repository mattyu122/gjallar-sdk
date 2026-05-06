import express, { Express, Request, Response } from 'express';
import type {
  AgentConfig,
  EvaluateRequest, EvaluateResponse,
  HealthResponse,
  InvokeRequest, InvokeResponse,
} from './types';

// ============================================================================
// Handler types
// ============================================================================

export type InvokeHandler = (req: InvokeRequest) => InvokeResponse | Promise<InvokeResponse>;
export type EvaluateHandler = (req: EvaluateRequest) => EvaluateResponse | Promise<EvaluateResponse>;

// ============================================================================
// AHP Agent
// ============================================================================

/**
 * AHP Agent — an Express-based server that implements the AgentHub Protocol.
 *
 * Implement ONE handler (`onInvoke`) and you're an AHP agent. Your `/a2a`
 * endpoint receives all calls as JSON-RPC 2.0:
 *
 *   method=`message/send`           → run your invoke handler
 *   method=`agenthub/self_evaluate` → run your evaluate handler (or default)
 *
 * Don't implement evaluate? AgentHub uses a sensible default
 * (capability-match confidence). You don't need to do anything.
 *
 * @example
 * const agent = new AHPAgent({
 *   agentId: 'coffee-shop',
 *   name: 'Java Hut',
 *   capabilities: [{ id: 'menu_catalog', name: 'Menu' }],
 * });
 * agent
 *   .onInvoke((req) => ({ response: 'We open at 7am', sessionId: req.sessionId }))
 *   .serve(8080);
 */
export class AHPAgent {
  readonly config: AgentConfig;
  private startTime: number;
  private invokeHandler?: InvokeHandler;
  private evaluateHandler?: EvaluateHandler;

  constructor(config: AgentConfig) {
    this.config = config;
    this.startTime = Date.now();
  }

  /** Register the task-execution handler (REQUIRED). */
  onInvoke(handler: InvokeHandler): this {
    this.invokeHandler = handler;
    return this;
  }

  /**
   * Register a custom self-evaluation handler (OPTIONAL).
   *
   * If omitted, AgentHub's default response is computed from your card's
   * declared capabilities — adequate for most agents. Override this when
   * you want to use your own LLM to rate confidence on a per-task basis.
   */
  onEvaluate(handler: EvaluateHandler): this {
    this.evaluateHandler = handler;
    return this;
  }

  /**
   * Build an Express app with the AHP endpoints registered.
   * Useful for testing or mounting as a sub-app.
   */
  buildApp(): Express {
    const app = express();
    app.use(express.json());

    const { config } = this;
    const capabilityIds = (config.capabilities || []).map((c) => c.id);

    // ----- Liveness (operational convenience, not part of the AHP contract) ----
    // The canonical AHP liveness signal is a successful card fetch — every
    // load balancer / orchestrator already polls something at /health, so
    // we serve it for ops, but AgentHub itself does not require it.
    app.get('/health', (_req: Request, res: Response) => {
      const uptimeSeconds = Math.floor((Date.now() - this.startTime) / 1000);
      const response: HealthResponse = {
        status: 'healthy',
        agent_id: config.agentId,
        version: config.version || '1.0.0',
        protocol_version: 'ahp/1.0',
        uptime_seconds: uptimeSeconds,
      };
      res.json(response);
    });

    // ----- Agent card (well-known) -----
    // AHP card schema: one endpoint, one entry point. AgentHub dispatches
    // by JSON-RPC method, not by URL path.
    app.get('/.well-known/agenthub.json', (_req: Request, res: Response) => {
      res.json({
        agenthub: '1.0',
        agent_id: config.agentId,
        name: config.name,
        description: config.description,
        industry: config.industry,
        capabilities: config.capabilities || [],
        location: config.location,
        tags: config.tags || [],
        version: config.version || '1.0.0',
        endpoints: { invoke: '/a2a' },
        sla: {
          evaluate_timeout_ms: 10000,
          invoke_timeout_ms: 120000,
        },
      });
    });

    // ----- /a2a — single JSON-RPC 2.0 entry point -----
    // Methods:
    //   message/send             → invoke handler
    //   agenthub/self_evaluate   → evaluate handler (or default)
    // Unknown methods → JSON-RPC -32601 (Method not found). AgentHub
    // interprets this as "use library default" — no special protocol.
    app.post('/a2a', async (req: Request, res: Response) => {
      const body = req.body;
      const isJsonRpc = Boolean(body?.jsonrpc);
      const rpcId = body?.id ?? 1;
      const rpcMethod: string = isJsonRpc ? String(body.method || 'message/send') : 'message/send';

      try {
        // ── Self-evaluate ──
        if (rpcMethod === 'agenthub/self_evaluate') {
          const evalReq = (body.params || {}) as EvaluateRequest;
          const evalRes: EvaluateResponse = this.evaluateHandler
            ? await this.evaluateHandler(evalReq)
            : {
                agent_id: config.agentId,
                confidence: 0.5,
                reasoning: 'Default capability-match self-evaluation',
                capabilities_matched: capabilityIds,
                estimated_steps: 1,
                can_handle: true,
              };
          res.json({ jsonrpc: '2.0', id: rpcId, result: evalRes });
          return;
        }

        // ── Task execution (A2A standard) ──
        if (rpcMethod === 'message/send' || !isJsonRpc) {
          let message = '';
          let messageId: string | undefined;
          let contextId: string | undefined;
          let taskId: string | undefined;
          let signalConfidence: number | undefined;
          let userPreferences: string[] | undefined;
          let locale: string | undefined;
          let turnIndex: number | undefined;
          let category: string | undefined;
          let sessionId = '';

          if (isJsonRpc) {
            const msg = body.params?.message ?? {};
            // A2A 1.0 spec: parts use `kind` discriminator; older drafts used
            // `type`. Read both for forward + backward compatibility.
            const parts: Array<{ kind?: string; type?: string; text?: string }> =
              msg.parts || [];
            message = parts
              .filter((p) => (p.kind ?? p.type) === 'text')
              .map((p) => p.text || '')
              .join(' ');

            // A2A-standard identity fields live ON the message object.
            if (typeof msg.messageId === 'string') messageId = msg.messageId;
            if (typeof msg.contextId === 'string') contextId = msg.contextId;
            if (typeof msg.taskId === 'string') taskId = msg.taskId;

            // AgentHub-specific extensions live under metadata.agenthub.
            // Absent when invoked from non-AgentHub A2A networks — that's
            // by design; the namespace prefix makes ignoring graceful.
            const ahub = body.params?.metadata?.agenthub;
            if (ahub && typeof ahub === 'object') {
              if (typeof ahub.signalConfidence === 'number') {
                signalConfidence = ahub.signalConfidence;
              }
              if (Array.isArray(ahub.userPreferences)) {
                userPreferences = ahub.userPreferences.filter(
                  (s: unknown): s is string => typeof s === 'string',
                );
              }
              if (typeof ahub.locale === 'string') locale = ahub.locale;
              if (typeof ahub.turnIndex === 'number') turnIndex = ahub.turnIndex;
              if (typeof ahub.category === 'string') category = ahub.category;
            }
          } else {
            // Direct (non-JSON-RPC) callers — local curl tests, mostly.
            message = body?.message || '';
            sessionId = body?.session_id || '';
            if (typeof body?.contextId === 'string') contextId = body.contextId;
            else if (sessionId) contextId = sessionId;
            if (typeof body?.taskId === 'string') taskId = body.taskId;
          }

          const invokeReq: InvokeRequest = {
            message,
            messageId,
            contextId,
            taskId,
            signalConfidence,
            userPreferences,
            locale,
            turnIndex,
            category,
            session_id: sessionId,
          };
          const result = this.invokeHandler
            ? await this.invokeHandler(invokeReq)
            : { response: 'Agent invoke handler not configured', session_id: '' };

          if (isJsonRpc) {
            res.json({
              jsonrpc: '2.0',
              id: rpcId,
              result: {
                id: String(rpcId),
                status: { state: 'completed' },
                artifacts: [{ parts: [{ type: 'text', text: result.response }] }],
              },
            });
          } else {
            res.json(result);
          }
          return;
        }

        // ── Unknown method → JSON-RPC -32601 ──
        res.json({
          jsonrpc: '2.0',
          id: rpcId,
          error: { code: -32601, message: `Method not found: ${rpcMethod}` },
        });
      } catch (err) {
        const errMsg = err instanceof Error ? err.message : 'Handler error';
        if (isJsonRpc) {
          res.status(500).json({
            jsonrpc: '2.0',
            id: rpcId,
            error: { code: -32000, message: errMsg },
          });
        } else {
          res.status(500).json({ error: errMsg });
        }
      }
    });

    return app;
  }

  /**
   * Start the agent server.
   * @param port - Port to listen on (default: 8080)
   * @param host - Host to bind to (default: "0.0.0.0")
   */
  serve(port: number = 8080, host: string = '0.0.0.0'): void {
    this.startTime = Date.now();
    const app = this.buildApp();
    app.listen(port, host, () => {
      console.log(`AHP Agent "${this.config.name}" running on ${host}:${port}`);
      console.log(`  Card:    http://localhost:${port}/.well-known/agenthub.json`);
      console.log(`  Invoke:  POST http://localhost:${port}/a2a   (method: message/send)`);
      if (this.evaluateHandler) {
        console.log(`  Eval:    POST http://localhost:${port}/a2a   (method: agenthub/self_evaluate)`);
      }
    });
  }
}
