"""Validate reviewed release data and package identity without importing the SDK.

This standard-library-only preparation runs in a credential-free build job.
The resulting JSON is the only artifact consumed by notification jobs.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
import tomllib
import zipfile
from datetime import UTC, datetime
from email.parser import Parser
from pathlib import Path
from urllib.parse import urlsplit

VERSION_PATTERN = r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
MAX_JSON_BYTES = 128_000
TEXT_LIMITS = {
    "title": 160,
    "summary": 2000,
    "affected_versions": 500,
    "coding_agent_prompt": 12_000,
}
LIST_LIMITS = {"changes": (40, 1000), "upgrade_steps": (20, 2000)}
REQUIRED_FIELDS = {
    "version",
    "packages",
    "title",
    "summary",
    "change_type",
    "changes",
    "upgrade_steps",
    "coding_agent_prompt",
    "release_notes_url",
    "published_at",
    "action_required",
}
OPTIONAL_FIELDS = {"affected_versions", "support_ends_at"}


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field in reviewed release data")
        result[key] = value
    return result


def _read_json(path: Path) -> dict:
    if path.stat().st_size > MAX_JSON_BYTES:
        raise ValueError("Release JSON exceeds the size limit")
    value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    if not isinstance(value, dict):
        raise ValueError("Release JSON must be an object")
    return value


def _text(value: object, field: str, maximum: int) -> str:
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= maximum:
        raise ValueError(f"Invalid {field} in reviewed release data")
    return value.strip()


def _timestamp(value: object, field: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be an aware ISO timestamp")
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"Invalid {field} timestamp") from exc
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError(f"{field} must include its timezone")
    return timestamp.astimezone(UTC)


def _reviewed_data(data: dict, version: str, trigger_package: str, now: datetime) -> dict:
    if REQUIRED_FIELDS - data.keys() or data.keys() - REQUIRED_FIELDS - OPTIONAL_FIELDS:
        raise ValueError("Release JSON has missing or unknown fields")
    if data["version"] != version:
        raise ValueError("Reviewed version does not match the release tag")
    packages = data["packages"]
    if (
        not isinstance(packages, list)
        or not 1 <= len(packages) <= 2
        or any(package not in ("python", "typescript") for package in packages)
        or len(set(packages)) != len(packages)
        or trigger_package not in packages
    ):
        raise ValueError("Invalid intended package availability")
    result = {**data, "packages": sorted(packages)}
    for field, maximum in TEXT_LIMITS.items():
        value = data.get(field)
        if field == "coding_agent_prompt":
            if not isinstance(value, str) or not value.strip() or len(value) > maximum:
                raise ValueError("Invalid coding_agent_prompt in reviewed release data")
            result[field] = value
            continue
        result[field] = (
            None if field == "affected_versions" and value is None else _text(value, field, maximum)
        )
    for field, (maximum_items, maximum_length) in LIST_LIMITS.items():
        items = data[field]
        if not isinstance(items, list) or not 1 <= len(items) <= maximum_items:
            raise ValueError(f"Invalid {field} list")
        result[field] = [_text(item, field, maximum_length) for item in items]
    if data["change_type"] not in ("improvement", "bug_fix", "security", "breaking_change"):
        raise ValueError("Invalid release change type")
    if not isinstance(data["action_required"], bool):
        raise ValueError("action_required must be a JSON boolean")
    notes = data["release_notes_url"]
    if not isinstance(notes, str) or len(notes) > 2048 or any(char.isspace() for char in notes):
        raise ValueError("Invalid release notes URL")
    url = urlsplit(notes)
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username is not None
        or url.password is not None
    ):
        raise ValueError("Release notes must use HTTPS without credentials")
    # Accessing port also rejects malformed port numbers.
    _ = url.port
    published = _timestamp(data["published_at"], "published_at")
    if published > now:
        raise ValueError("Reviewed publication timestamp cannot be in the future")
    support = data.get("support_ends_at")
    deadline = _timestamp(support, "support_ends_at") if support is not None else None
    if deadline is not None and deadline < published:
        raise ValueError("Support cannot end before publication")
    result["published_at"] = published.isoformat().replace("+00:00", "Z")
    result["support_ends_at"] = deadline.isoformat().replace("+00:00", "Z") if deadline else None
    return result


def _python_version(root: Path, version: str) -> None:
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8")).get(
        "project", {}
    )
    if (
        not isinstance(project, dict)
        or project.get("name") != "gjallar"
        or project.get("version") != version
    ):
        raise ValueError("pyproject.toml identity does not match the release tag")
    source = ast.parse((root / "src/gjallar/__init__.py").read_text(encoding="utf-8"))
    assignments = [
        statement.value
        for statement in source.body
        if isinstance(statement, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "__version__"
            for target in statement.targets
        )
    ]
    if (
        len(assignments) != 1
        or not isinstance(assignments[0], ast.Constant)
        or assignments[0].value != version
    ):
        raise ValueError("SDK __version__ does not match the release tag")


def _wheel_version(directory: Path | None, version: str) -> None:
    wheels = list(directory.glob("*.whl")) if directory is not None else []
    if len(wheels) != 1:
        raise ValueError("Exactly one built wheel is required for a Python release")
    with zipfile.ZipFile(wheels[0]) as archive:
        names = [name for name in archive.namelist() if name.endswith(".dist-info/METADATA")]
        expected = f"gjallar-{version}.dist-info/METADATA"
        if names != [expected] or archive.getinfo(expected).file_size > MAX_JSON_BYTES:
            raise ValueError("Built wheel identity does not match the release tag")
        metadata = Parser().parsestr(archive.read(expected).decode("utf-8"))
    if metadata.get_all("Name") != ["gjallar"] or metadata.get_all("Version") != [version]:
        raise ValueError("Built wheel metadata does not match the release tag")


def prepare_notice(
    root: Path,
    *,
    tag: str,
    trigger_package: str,
    wheel_dir: Path | None = None,
    source_only: bool = False,
    now: datetime | None = None,
) -> dict:
    """Return stable reviewed metadata bound to the exact package release tag."""
    prefix = {"python": "v", "typescript": "ts-v"}.get(trigger_package)
    if prefix is None or len(tag) > 45 or not re.fullmatch(prefix + VERSION_PATTERN, tag):
        raise ValueError("A stable exact version tag is required for production publication")
    version = tag.removeprefix(prefix)
    if len(version) > 40:
        raise ValueError("Release version exceeds the API schema limit")
    try:
        data = _read_json(root / "releases" / f"{version}.json")
    except FileNotFoundError as exc:
        raise ValueError("The reviewed releases/<version>.json record is required") from exc
    result = _reviewed_data(data, version, trigger_package, now or datetime.now(UTC))
    if trigger_package == "python":
        _python_version(root, version)
        if not source_only:
            _wheel_version(wheel_dir, version)
    else:
        package = _read_json(root / "typescript/package.json")
        if package.get("name") != "gjallar-sdk" or package.get("version") != version:
            raise ValueError("npm package identity does not match the release tag")
    return {**result, "trigger_package": trigger_package}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--tag", required=True)
    parser.add_argument("--trigger-package", choices=("python", "typescript"), required=True)
    parser.add_argument("--wheel-dir", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check-source", action="store_true")
    mode.add_argument(
        "--notification-only",
        action="store_true",
        help="Prepare a post-publication notice from source; the API verifies registry availability",
    )
    parser.add_argument("--output", type=Path, default=Path("release-notice.json"))
    args = parser.parse_args(argv)
    try:
        notice = prepare_notice(
            args.root,
            tag=args.tag,
            trigger_package=args.trigger_package,
            wheel_dir=args.wheel_dir,
            source_only=args.check_source or args.notification_only,
        )
        if not args.check_source:
            args.output.write_text(
                json.dumps(notice, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
    except (OSError, ValueError, SyntaxError, zipfile.BadZipFile) as exc:
        print(f"Release metadata preparation failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
