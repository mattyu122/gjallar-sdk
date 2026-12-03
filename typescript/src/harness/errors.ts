/**
 * Harness rejection error carrying actionable What/Why/Fix (lecture-09/10).
 *
 * A guard that merely blocks is a guard the operator can't debug.
 * `HarnessReject` keeps a stable machine `reason` (assertable in tests)
 * alongside a human `what`/`why`/`fix` surface and the correlating
 * `request_id`.
 *
 * Only the SDK's own guards (size, rate, signature) answer with
 * `HarnessReject`'s status and code. Whatever the agent's own code refuses or
 * fails to answer leaves as JSON-RPC `-32000`: Gjallar treats every agent as
 * an untrusted third party, so nothing an agent throws may pass for a guard's
 * refusal and keep a failed turn from counting. Neither class below extends
 * `HarnessReject`, or it would leave through that branch with the author's
 * status.
 */

export const AGENT_REFUSAL_RPC_CODE = -32000;
export const EMPTY_REPLY_CLASS = "EmptyReply";

export interface HarnessRejectInit {
  readonly httpStatus: number;
  readonly rpcCode: number;
  /** Stable machine code, e.g. "untrusted_issuer_key". */
  readonly reason: string;
  readonly what: string;
  readonly why: string;
  readonly fix: string;
  readonly requestId?: string;
}

export class HarnessReject extends Error {
  readonly httpStatus: number;
  readonly rpcCode: number;
  /** Stable machine code, e.g. "untrusted_issuer_key". */
  readonly reason: string;
  readonly what: string;
  readonly why: string;
  readonly fix: string;
  readonly requestId: string;

  constructor(init: HarnessRejectInit) {
    // Python __str__: f"{reason}: {what} (why: {why}; fix: {fix})"
    super(`${init.reason}: ${init.what} (why: ${init.why}; fix: ${init.fix})`);
    this.name = "HarnessReject";
    this.httpStatus = init.httpStatus;
    this.rpcCode = init.rpcCode;
    this.reason = init.reason;
    this.what = init.what;
    this.why = init.why;
    this.fix = init.fix;
    this.requestId = init.requestId ?? "";
  }
}

export interface AgentRefusalInit {
  readonly reason: string;
  readonly what: string;
  readonly why: string;
  readonly fix: string;
  readonly requestId: string;
}

/**
 * A `HarnessReject` the agent's own code threw: an input validator, the
 * handler, an output filter or the eval handler. It keeps the author's
 * what/why/fix and drops the status and code.
 */
export class AgentRefusal extends Error {
  readonly reason: string;
  readonly what: string;
  readonly why: string;
  readonly fix: string;
  readonly requestId: string;

  constructor(init: AgentRefusalInit) {
    super(`${init.reason}: ${init.what} (why: ${init.why}; fix: ${init.fix})`);
    this.name = "AgentRefusal";
    this.reason = init.reason;
    this.what = init.what;
    this.why = init.why;
    this.fix = init.fix;
    this.requestId = init.requestId;
  }

  /** The refusal `reject` stands for, under this call's request id. */
  static of(reject: HarnessReject, requestId: string): AgentRefusal {
    return new AgentRefusal({
      reason: reject.reason,
      what: reject.what,
      why: reject.why,
      fix: reject.fix,
      requestId,
    });
  }
}

/** The agent's reply was blank once the output filters and the cap ran. */
export class EmptyReply extends Error {
  constructor(message = "the reply was blank after the output filters and the cap") {
    super(message);
    this.name = EMPTY_REPLY_CLASS;
  }
}
