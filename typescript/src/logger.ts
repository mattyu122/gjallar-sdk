/**
 * The SDK's leveled `[gjallar]` logger.
 *
 * Ports Python's `logging.getLogger("gjallar")`: every SDK log site goes
 * through here so an operator who lowers the level actually silences the SDK
 * (`serve({ logLevel })` / `setGjallarLogLevel()`), instead of some modules
 * continuing to stream to the console.
 *
 * It lives in its own module rather than in `server.ts` because the harness
 * (`harness/signature.ts`) and `history.ts` also log, and importing them from
 * `server.ts` would create a cycle (server -> pipeline -> signature -> server).
 *
 * Node has no logging framework in the standard library and this package ships
 * zero runtime dependencies, so `console` IS the sink — exactly as Python's
 * default handler writes to stderr. The level gate is what matters.
 */

const LOG_LEVELS = { debug: 10, info: 20, warning: 30, error: 40 } as const;
export type GjallarLogLevel = keyof typeof LOG_LEVELS;

let currentLogLevel: number = LOG_LEVELS.warning;

/**
 * Set the SDK logger level (`"debug" | "info" | "warning"/"warn" | "error"`).
 * Unknown values fall back to `"info"` (mirrors Python's
 * `getattr(logging, level.upper(), logging.INFO)`).
 */
export function setGjallarLogLevel(level: string): void {
  const key = String(level).toLowerCase();
  const normalized = key === "warn" ? "warning" : key;
  currentLogLevel =
    normalized in LOG_LEVELS ? LOG_LEVELS[normalized as GjallarLogLevel] : LOG_LEVELS.info;
}

export const logger = {
  debug(msg: string): void {
    if (currentLogLevel <= LOG_LEVELS.debug) console.debug(`[gjallar] ${msg}`);
  },
  info(msg: string): void {
    if (currentLogLevel <= LOG_LEVELS.info) console.log(`[gjallar] ${msg}`);
  },
  warning(msg: string): void {
    if (currentLogLevel <= LOG_LEVELS.warning) console.warn(`[gjallar] ${msg}`);
  },
  /** Python `logger.exception` — full error server-side, never on the wire. */
  exception(msg: string, err: unknown): void {
    if (currentLogLevel <= LOG_LEVELS.error) console.error(`[gjallar] ${msg}`, err);
  },
};
