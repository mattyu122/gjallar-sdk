/**
 * What `gjallar init` and `gjallar skill install` say when a write fails.
 *
 * Port of the Python SDK's `_write_failure.py`. Opening a file that cannot be
 * written names it in the error; a write that fails after the open — a full
 * disk (`ENOSPC`), a file over the size limit (`EFBIG`) — names nothing, and
 * `init` writes up to eight files. `writing(shown, write)` runs one file's
 * write and ties any system error to that file; the command catches the
 * resulting `WriteFailed` and reports it with `reportWriteFailure`.
 *
 * Every file written before the failure has already printed its line, so the
 * report points at those lines rather than repeating them. Re-running writes
 * the rest: both commands keep what is already there.
 */

import { print } from "./cli-shared.js";

/** A file could not be written: `shown` as its line would name it, and the
 * operating system's reason. */
export class WriteFailed extends Error {
  constructor(
    readonly shown: string,
    readonly reason: string,
    options?: { cause?: unknown },
  ) {
    super(`could not write ${shown}: ${reason}`, options);
  }
}

/**
 * Run `write`, tying any system error it throws to the file `shown` names.
 *
 * Always `shown`, never the error's own `path`: an atomic write fails on its
 * sibling `.tmp`, and that is not the file the operator asked for. Anything
 * that is not a system error (a bug) goes through untouched, as Python lets
 * everything but `OSError` through.
 */
export function writing<T>(shown: string, write: () => T): T {
  try {
    return write();
  } catch (exc) {
    if (isSystemError(exc)) throw new WriteFailed(shown, reason(exc), { cause: exc });
    throw exc;
  }
}

/** Print the failure and what is already in place; the exit code is 1. */
export function reportWriteFailure(failure: WriteFailed): number {
  print(`  error: ${failure.message}`);
  print("  every file listed above is in place; running the same command again writes the rest.");
  return 1;
}

/** Node's analogue of `OSError`: an error from a system call. */
function isSystemError(exc: unknown): exc is NodeJS.ErrnoException {
  if (!(exc instanceof Error)) return false;
  const { errno, syscall } = exc as NodeJS.ErrnoException;
  return typeof errno === "number" && typeof syscall === "string";
}

/**
 * libuv's words for the error, as Python's `strerror` gives them.
 *
 * Node writes `ENOSPC: no space left on device, write` (plus ` '<path>'` when
 * there is one); the code and the call are not the reason, and the file is
 * already named. Capitalised, libuv's words equal the C library's for most
 * errors — `No space left on device`, `Permission denied`, `Not a directory`
 * — so both SDKs print the same line; where they differ (`EISDIR`), each
 * prints its runtime's words (DESIGN.md, Accepted deviations). A message in
 * any other shape is printed whole.
 */
function reason(exc: NodeJS.ErrnoException): string {
  const head = `${exc.code}: `;
  const end = exc.message.indexOf(`, ${exc.syscall}`, head.length);
  if (!exc.message.startsWith(head) || end < 0) return exc.message;
  const words = exc.message.slice(head.length, end);
  return words.charAt(0).toUpperCase() + words.slice(1);
}
