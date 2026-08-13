/**
 * Harness rejection error carrying actionable What/Why/Fix (lecture-09/10).
 *
 * A guard that merely blocks is a guard the operator can't debug.
 * `HarnessReject` keeps a stable machine `reason` (assertable in tests)
 * alongside a human `what`/`why`/`fix` surface and the correlating
 * `request_id`.
 */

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
