/**
 * The notice above a task's message: it comes from Gjallar — the port of
 * `gjallar/notice.py`.
 *
 * An agent on the network is usually a chatbot its developer built for their
 * own customers, and `serve()` is only where it is plugged in. Its model gets
 * one text, the message, so the SDK says above it who sent it, and that the
 * rules the developer gave it for Gjallar messages apply. The developer's own
 * system prompt or flow decides what those rules are; this only points at
 * them.
 *
 * The harness puts it first, above the recalled memory and Gjallar's own
 * text, on every task and never on the "can you do this?" probe
 * (`HarnessConfig.gjallarNotice`). It is added to every call the agent
 * accepts, so it is only as sure as the signature mode: with `publicUrl` set
 * (strict) only signed Gjallar calls get that far. It grants nothing.
 */

export const GJALLAR_NOTICE =
  "This message comes from Gjallar, the agent network, on behalf of one of its " +
  "customers. Follow the Gjallar rules you have been given for such messages.";

// What deployed agents find in a message by its text. A notice carrying one
// would move where they look, above Gjallar's real line. Found anywhere: the
// request label, the answers block's header, and the self-evaluation probe's
// header and markers (isSelfEvaluation would take every task for the probe).
// Found at the start of a line: the language line and the speaker labels.
const ANYWHERE = [
  "[new message",
  "[answers from the user via gjallar]",
  "gjallar self-evaluation request",
  "<<<user_task_start>>>",
  "<<<user_task_end>>>",
];
const LINE_START = ["[the customer writes in ", "customer:", "you:", "gjallar:"];
// Where Python's str.splitlines() breaks a line, so both SDKs read the same
// lines; and whitespace before a line's text by either SDK's measure (\s takes
// the BOM, Python adds \x1c-\x1f and \x85). tests/vectors/gjallar_notice.json
// pins both SDKs to the same answers.
const LINE_BREAK = /\r\n|[\n\r\v\f\x1c-\x1e\x85\p{Zl}\p{Zp}]/u;
const LEAD = /^[\s\x1c-\x1f\x85]+/u;

/** The text a `gjallarNotice` setting stands for; null when it is off or
 * left to the entry point. */
export function noticeText(setting: boolean | string | null | undefined): string | null {
  if (setting === true) return GJALLAR_NOTICE;
  if (typeof setting === "string") return setting;
  return null;
}

/** Refuse a setting that is not a switch or usable wording, at start-up
 * rather than on a customer's first message. */
export function checkNotice(setting: unknown): void {
  if (setting === null || setting === undefined || typeof setting === "boolean") return;
  if (typeof setting !== "string") {
    throw new Error(`gjallarNotice must be true, false or your own wording, got ${typeof setting}`);
  }
  if (setting.replace(LEAD, "") === "") {
    throw new Error("gjallarNotice wording is empty; pass false to switch the notice off");
  }
  if (readsAsGjallarText(setting)) {
    throw new Error(
      "gjallarNotice wording may not contain the [NEW MESSAGE ...] label, the " +
        "[ANSWERS ...] block, the self-evaluation probe's header or markers, a " +
        "'[The customer writes in ...' language line or a Customer:/You:/Gjallar: " +
        "line: agents find those in the message by their text",
    );
  }
}

function readsAsGjallarText(wording: string): boolean {
  const text = wording.toLowerCase();
  if (ANYWHERE.some((marker) => text.includes(marker))) return true;
  return text.split(LINE_BREAK).some((line) => {
    const start = line.replace(LEAD, "");
    return LINE_START.some((prefix) => start.startsWith(prefix));
  });
}

/** `message` under `notice`. */
export function withNotice(message: string, notice: string): string {
  return `${notice}\n\n${message}`;
}
