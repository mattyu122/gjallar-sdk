/**
 * Replace a file's contents in one step.
 *
 * Port of the Python SDK's `_atomic_write.py`. A plain write truncates the
 * file and then fills it, so a kill or a full disk in between leaves it cut
 * short. `atomicWrite` writes a sibling `.tmp` and renames it over the file
 * instead: afterwards the file holds all of the new text or all of the old.
 *
 * Its own module so `commands/init.ts` and `commands/skill.ts` share one copy
 * (`init.ts` already imports `skill.ts`).
 */

import {
  chmodSync,
  closeSync,
  constants,
  lstatSync,
  openSync,
  readlinkSync,
  realpathSync,
  renameSync,
  statSync,
  unlinkSync,
  writeFileSync,
} from "node:fs";
import { dirname, resolve } from "node:path";

/**
 * Write `content` to `path` through a sibling `.tmp` and a rename, as pip's
 * `_atomic_write` does. The rename swaps the whole file in one step, so a kill
 * or a full disk mid-write leaves what was there before, or nothing, never a
 * truncated file. If the write or the rename fails, the `.tmp` goes with it and
 * the error propagates; a kill can still leave one behind, and the next write
 * of that file replaces it.
 *
 * It keeps what a plain write keeps. A symlink is written through: the rename
 * lands on the file it points at, even one not created yet, and the link stays
 * a link. An existing
 * file's permission bits carry over, where the new file would otherwise get
 * the umask's. And a file a plain write would be refused is refused, with the
 * same error: the rename needs only the directory's permission, so an existing
 * file is first opened for writing (not truncated) and closed — `EACCES` for a
 * read-only file, `EPERM` for an immutable one, as the OS says.
 *
 * The text lands as given: Node never turns `\n` into `\r\n`, and pip passes
 * `newline="\n"` so that Python's text mode does not either on Windows.
 */
export function atomicWrite(path: string, content: string): void {
  const target = realPath(path);
  const existing = statSync(target, { throwIfNoEntry: false });
  if (existing !== undefined) closeSync(openSync(path, constants.O_WRONLY));
  const tmp = `${target}.tmp`;
  try {
    writeFileSync(tmp, content);
    if (existing !== undefined) chmodSync(tmp, existing.mode & 0o7777);
    renameSync(tmp, target);
  } catch (exc) {
    try {
      unlinkSync(tmp);
    } catch {
      // Already gone, or cannot go: the error that stopped the write is the
      // one to report.
    }
    throw exc;
  }
}

/**
 * The file `path` names, through any symlinks — Python's `_real_path`, step for
 * step. A link to a file that is not there yet is followed one hop at a time
 * (`realpath` refuses a dangling link), so the write creates that file and the
 * link stays. `statSync` throws `ELOOP` for a link loop, or a chain longer than
 * the system follows, as a plain write's open does.
 */
function realPath(path: string): string {
  const entry = lstatSync(path, { throwIfNoEntry: false });
  if (entry === undefined || !entry.isSymbolicLink()) return path;
  if (statSync(path, { throwIfNoEntry: false }) !== undefined) return realpathSync(path);
  return realPath(resolve(dirname(path), readlinkSync(path)));
}
