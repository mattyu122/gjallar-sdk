/**
 * Terminal colour and line formatters for the CLI — port of the Python
 * SDK's `_term.py`: `ok` (green ✓), `warn` (yellow ⚠) and `err` (red ✗)
 * lines, in colour only on a terminal.
 */

interface Palette {
  readonly green: string;
  readonly yellow: string;
  readonly red: string;
  readonly bold: string;
  readonly dim: string;
  readonly reset: string;
}

const NO_COLOR: Palette = {
  green: "",
  yellow: "",
  red: "",
  bold: "",
  dim: "",
  reset: "",
};

const ANSI: Palette = {
  green: "\u001b[32m",
  yellow: "\u001b[33m",
  red: "\u001b[31m",
  bold: "\u001b[1m",
  dim: "\u001b[2m",
  reset: "\u001b[0m",
};

/** Colors degrade to empty strings when stdout isn't a TTY, `NO_COLOR` is set,
 * or `TERM=dumb` — so piped output and CI logs stay free of escape garbage.
 * Resolved per call (not at import) so tests and `NO_COLOR` always win. */
export function palette(): Palette {
  const useColor =
    process.stdout.isTTY === true &&
    process.env["NO_COLOR"] === undefined &&
    (process.env["TERM"] ?? "") !== "dumb";
  return useColor ? ANSI : NO_COLOR;
}

export const ok = (msg: string): string => `  ${palette().green}✓${palette().reset} ${msg}`;
export const warn = (msg: string): string => `  ${palette().yellow}⚠${palette().reset} ${msg}`;
export const err = (msg: string): string => `  ${palette().red}✗${palette().reset} ${msg}`;
