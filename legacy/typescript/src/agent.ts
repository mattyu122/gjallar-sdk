import express, { Express, Request, Response } from 'express';
import type {
  AgentConfig,
  SignalRequest, SignalResponse,
  EvaluateRequest, EvaluateResponse,
  InvokeRequest, InvokeResponse,
  HealthResponse,
  ReportRequest, ReportResponse,
} from './types';

// ============================================================================
// Handler types
// ============================================================================

export type SignalHandler = (req: SignalRequest) => SignalResponse | Promise<SignalResponse>;
export type EvaluateHandler = (req: EvaluateRequest) => EvaluateResponse | Promise<EvaluateResponse>;
export type InvokeHandler = (req: InvokeRequest) => InvokeResponse | Promise<InvokeResponse>;
export type ReportHandler = (req: ReportRequest) => ReportResponse | Promise<ReportResponse>;

// ============================================================================
// AHP Agent
// ============================================================================

/**
 * AHP Agent — an Express-based server that implements the AgentHub Protocol.
 *
 * Usage:
 * ```ts
 * const agent = new AHPAgent({ agentId: '...', name: '...', description: '...' });
 * agent
 *   .onSignal((req) => ({ ... }))
 *   .onEvaluate((req) => ({ ... }))
 *   .onInvoke((req) => ({ ... }))
 *   .serve(8080);
 * ```
 */
export class AHPAgent {
  readonly config: AgentConfig;
  private startTime: number;
  private signalHandler?: SignalHandler;
  private evaluateHandler?: EvaluateHandler;
  private invokeHandler?: InvokeHandler;
  private reportHandler?: ReportHandler;

  constructor(config: AgentConfig) {
    this.config = config;
    this.startTime = Date.now();
  }

  /** Register a handler for the signal phase (lightweight, code-only, no PII). */
  onSignal(handler: SignalHandler): this {
    this.signalHandler = handler;
    return this;
  }

  /** Register a handler for the evaluate phase (LLM-powered, full task). */
  onEvaluate(handler: EvaluateHandler): this {
    this.evaluateHandler = handler;
    return this;
  }

  /** Register a handler for task invocation (the main agent logic). */
  onInvoke(handler: InvokeHandler): this {
    this.invokeHandler = handler;
    return this;
  }

  /** Register a handler for post-task outcome reports. */
  onReport(handler: ReportHandler): this {
    this.reportHandler = handler;
    return this;
  }

  /**
   * Build an Express app with all AHP endpoints registered.
   * Useful for testing or mounting as a sub-app.
   */
  buildApp(): Express {
    const app = express();
    app.use(express.json());

    const { config } = this;
    const capabilityIds = (config.capabilities || []).map((c) => c.id);

    // ----- Health check -----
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
        endpoints: {
          signal: '/agenthub/signal',
          evaluate: '/agenthub/evaluate',
          invoke: '/a2a',
          health: '/health',
          report: '/agenthub/report',
        },
        sla: {
          signal_timeout_ms: 3000,
          evaluate_timeout_ms: 10000,
          invoke_timeout_ms: 120000,
        },
      });
    });

    // ----- Signal (Phase 2) -----
    app.post('/agenthub/signal', async (req: Request, res: Response) => {
      try {
        if (!this.signalHandler) {
          // Default: volunteer if any required capability matches
          const body = req.body as SignalRequest;
          const matched = (body.required_capabilities || []).filter(
            (cap) => capabilityIds.includes(cap),
          );
          const volunteer = matched.length > 0 || (body.required_capabilities || []).length === 0;
          const confidence = matched.length > 0
            ? matched.length / Math.max(body.required_capabilities.length, 1)
            : 0.5;

          const response: SignalResponse = {
            agent_id: config.agentId,
            volunteer,
            confidence,
            matched_capabilities: matched,
          };
          res.json(response);
          return;
        }
        const result = await this.signalHandler(req.body as SignalRequest);
        res.json(result);
      } catch (err) {
        const message = err instanceof Error ? err.message : 'Signal handler error';
        res.status(500).json({ error: message });
      }
    });

    // ----- Evaluate (Phase 3) -----
    app.post('/agenthub/evaluate', async (req: Request, res: Response) => {
      try {
        if (!this.evaluateHandler) {
          const response: EvaluateResponse = {
            agent_id: config.agentId,
            confidence: 0.5,
            reasoning: 'No custom evaluation logic configured',
            capabilities_matched: capabilityIds,
            estimated_steps: 1,
            can_handle: true,
          };
          res.json(response);
          return;
        }
        const result = await this.evaluateHandler(req.body as EvaluateRequest);
        res.json(result);
      } catch (err) {
        const message = err instanceof Error ? err.message : 'Evaluate handler error';
        res.status(500).json({ error: message });
      }
    });

    // ----- Invoke via A2A (Phase 4) -----
    app.post('/a2a', async (req: Request, res: Response) => {
      try {
        const body = req.body;
        let message = '';
        let sessionId = '';
        const isJsonRpc = Boolean(body.jsonrpc);

        if (isJsonRpc) {
          // JSON-RPC 2.0 format (from AgentHub orchestrator)
          const parts: Array<{ type: string; text?: string }> =
            body.params?.message?.parts || [];
          message = parts
            .filter((p) => p.type === 'text')
            .map((p) => p.text || '')
            .join(' ');
        } else {
          // Direct format
          message = body.message || '';
          sessionId = body.session_id || '';
        }

        const invokeReq: InvokeRequest = { message, session_id: sessionId };
        const result = this.invokeHandler
          ? await this.invokeHandler(invokeReq)
          : { response: 'Agent invoke handler not configured', session_id: '' };

        if (isJsonRpc) {
          res.json({
            jsonrpc: '2.0',
            id: body.id || 1,
            result: {
              id: String(body.id || 1),
              status: { state: 'completed' },
              artifacts: [{ parts: [{ type: 'text', text: result.response }] }],
            },
          });
        } else {
          res.json(result);
        }
      } catch (err) {
        const message = err instanceof Error ? err.message : 'Invoke handler error';
        if (req.body?.jsonrpc) {
          res.status(500).json({
            jsonrpc: '2.0',
            id: req.body.id || 1,
            error: { code: -32000, message },
          });
        } else {
          res.status(500).json({ error: message });
        }
      }
    });

    // ----- Report (post-task feedback) -----
    app.post('/agenthub/report', async (req: Request, res: Response) => {
      try {
        if (!this.reportHandler) {
          res.json({ received: true } satisfies ReportResponse);
          return;
        }
        const result = await this.reportHandler(req.body as ReportRequest);
        res.json(result);
      } catch (err) {
        const message = err instanceof Error ? err.message : 'Report handler error';
        res.status(500).json({ error: message });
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
      console.log(`  Health:    http://localhost:${port}/health`);
      console.log(`  Card:      http://localhost:${port}/.well-known/agenthub.json`);
      console.log(`  Signal:    POST http://localhost:${port}/agenthub/signal`);
      console.log(`  Evaluate:  POST http://localhost:${port}/agenthub/evaluate`);
      console.log(`  Invoke:    POST http://localhost:${port}/a2a`);
      console.log(`  Report:    POST http://localhost:${port}/agenthub/report`);
    });
  }
}
