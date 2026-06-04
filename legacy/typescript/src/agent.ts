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
// Gjall Agent
// ============================================================================

/**
 * Gjall Agent — an Express-based server that implements the Gjall Protocol.
 *
 * Implement ONE handler (`onInvoke`) and you're a Gjall agent. Your `/a2a`
 * endpoint receives all calls as JSON-RPC 2.0 `message/send`:
 *
 *   message/send → run your invoke handler. Self-evaluation rides the same
 *   method, flagged by `metadata.gjall.intent="self_evaluate"` — register an
 *   optional eval handler to answer it, or let your invoke handler's LLM
 *   follow the embedded eval prompt.
 *
 * Don't implement evaluate? Gjall uses a sensible default
 * (capability-match confidence). You don't need to do anything.
 *
 * @example
 * const agent = new GjallAgent({
 *   agentId: 'coffee-shop',
 *   name: 'Java Hut',
 *   capabilities: [{ id: 'menu_catalog', name: 'Menu' }],
 * });
 * agent
 *   .onInvoke((req) => ({ response: 'We open at 7am', sessionId: req.sessionId }))
 *   .serve(8080);
 */
export class GjallAgent {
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
   * If omitted, Gjall's default response is computed from your card's
   * declared capabilities — adequate for most agents. Override this when
   * you want to use your own LLM to rate confidence on a per-task basis.
   */
  onEvaluate(handler: EvaluateHandler): this {
    this.evaluateHandler = handler;
    return this;
  }

  /**
   * Build an Express app with the Gjall endpoints registered.
   * Useful for testing or mounting as a sub-app.
   */
  buildApp(): Express {
    const app = express();
    app.use(express.json());

    const { config } = this;

    // ----- Liveness (operational convenience, not part of the Gjall contract) ----
    // The canonical Gjall liveness signal is a successful card fetch — every
    // load balancer / orchestrator already polls something at /health, so
    // we serve it for ops, but Gjall itself does not require it.
    app.get('/health', (_req: Request, res: Response) => {
      const uptimeSeconds = Math.floor((Date.now() - this.startTime) / 1000);
      const response: HealthResponse = {
        status: 'healthy',
        agent_id: config.agentId,
        version: config.version || '1.0.0',
        protocol_version: 'gjall/1.0',
        uptime_seconds: uptimeSeconds,
      };
      res.json(response);
    });

    // ----- Agent card (well-known) -----
    // Gjall card schema: one endpoint, one entry point. Gjall dispatches
    // by JSON-RPC method, not by URL path.
    app.get('/.well-known/gjall.json', (_req: Request, res: Response) => {
      res.json({
        gjall: '1.0',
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
    //   message/send → invoke handler. Carries BOTH task execution and
    //                  self-evaluation; the latter is flagged by
    //                  metadata.gjall.intent="self_evaluate" (handled below).
    // Unknown methods → JSON-RPC -32601 (Method not found). Gjall
    // interprets this as "use library default" — no special protocol.
    // (The standalone agenthub/self_evaluate method was removed in 0.8.0.)
    app.post('/a2a', async (req: Request, res: Response) => {
      const body = req.body;
      const isJsonRpc = Boolean(body?.jsonrpc);
      const rpcId = body?.id ?? 1;
      const rpcMethod: string = isJsonRpc ? String(body.method || 'message/send') : 'message/send';

      try {
        // ── Task execution + self-evaluation (A2A standard) ──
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
          let evalIntent: string | undefined;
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

            // Gjall-specific extensions live under metadata.gjall.
            // Absent when invoked from non-Gjall A2A networks — that's
            // by design; the namespace prefix makes ignoring graceful.
            const ahub = body.params?.metadata?.gjall;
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
              if (typeof ahub.intent === 'string') evalIntent = ahub.intent;
            }
          } else {
            // Direct (non-JSON-RPC) callers — local curl tests, mostly.
            message = body?.message || '';
            sessionId = body?.session_id || '';
            if (typeof body?.contextId === 'string') contextId = body.contextId;
            else if (sessionId) contextId = sessionId;
            if (typeof body?.taskId === 'string') taskId = body.taskId;
          }

          // Self-evaluation (0.8.0+) rides message/send, flagged by
          // metadata.gjall.intent. When an eval handler is registered, route
          // to it; otherwise fall through to the main handler, whose LLM
          // follows the eval prompt + JSON-format spec embedded in the message
          // text (mirrors the Python SDK's intent dispatch).
          if (evalIntent === 'self_evaluate' && this.evaluateHandler) {
            const evalReq: EvaluateRequest = {
              contextId,
              task_id: taskId ?? messageId ?? 'eval',
              message,
              user_preferences: userPreferences ?? [],
              signal_confidence: signalConfidence ?? 0,
              category: category ?? '',
            };
            const evalRes: EvaluateResponse = await this.evaluateHandler(evalReq);
            if (isJsonRpc) {
              res.json({ jsonrpc: '2.0', id: rpcId, result: evalRes });
            } else {
              res.json(evalRes);
            }
            return;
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
      console.log(`Gjall Agent "${this.config.name}" running on ${host}:${port}`);
      console.log(`  Card:    http://localhost:${port}/.well-known/gjall.json`);
      console.log(`  Invoke:  POST http://localhost:${port}/a2a   (method: message/send)`);
      if (this.evaluateHandler) {
        console.log(`  Eval:    POST http://localhost:${port}/a2a   (message/send, metadata.gjall.intent=self_evaluate)`);
      }
    });
  }
}
