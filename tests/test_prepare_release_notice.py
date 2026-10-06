"""Release metadata is reviewed data, never code or an inferred release."""

from __future__ import annotations

import json
import re
import runpy
import textwrap
import urllib.error
import zipfile
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parents[1] / "scripts/prepare_release_notice.py"
VERSION = "9.9.1"
NOW = datetime(2026, 10, 5, 12, tzinfo=UTC)
SENDERS = [("python", "github"), ("python", "gitlab"), ("typescript", "gitlab")]


def payload():
    return {
        "version": VERSION,
        "packages": ["python", "typescript"],
        "title": "SDK release",
        "summary": "Reviewed changes.",
        "change_type": "bug_fix",
        "changes": ["Fix validation."],
        "affected_versions": "Earlier versions.",
        "upgrade_steps": ["Test and redeploy the agent."],
        "coding_agent_prompt": (
            f"Upgrade this project's Gjallar SDK to {VERSION}. "
            "Fix validation according to this release, preserve the existing agent, "
            "run its tests, and report deployment steps without deploying."
        ),
        "release_notes_url": "https://gjallarai.com/docs",
        "published_at": "2026-10-05T10:00:00Z",
        "support_ends_at": None,
        "action_required": False,
    }


@pytest.fixture
def root(tmp_path):
    (tmp_path / "releases").mkdir()
    (tmp_path / "src/gjallar").mkdir(parents=True)
    (tmp_path / "typescript").mkdir()
    (tmp_path / "dist").mkdir()
    (tmp_path / "releases" / f"{VERSION}.json").write_text(json.dumps(payload()))
    (tmp_path / "pyproject.toml").write_text(
        f'[project]\nname = "gjallar"\nversion = "{VERSION}"\n'
    )
    (tmp_path / "src/gjallar/__init__.py").write_text(f'__version__ = "{VERSION}"\n')
    (tmp_path / "typescript/package.json").write_text(
        json.dumps({"name": "gjallar-sdk", "version": VERSION})
    )
    wheel(tmp_path)
    return tmp_path


def wheel(root, version=VERSION, name="gjallar"):
    path = root / "dist" / f"gjallar-{VERSION}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            f"gjallar-{VERSION}.dist-info/METADATA", f"Name: {name}\nVersion: {version}\n"
        )
    return path


def prepare(root, package="python", **kwargs):
    module = runpy.run_path(str(MODULE))
    return module["prepare_notice"](
        root,
        tag=("v" if package == "python" else "ts-v") + VERSION,
        trigger_package=package,
        now=NOW,
        **kwargs,
    )


def test_prepares_stable_reviewed_artifact_and_never_infers_availability(root):
    first = prepare(root, wheel_dir=root / "dist")
    second = prepare(root, wheel_dir=root / "dist")
    assert first == second
    assert first == payload() | {"trigger_package": "python"}
    assert first["packages"] == ["python", "typescript"]
    assert first["published_at"] == "2026-10-05T10:00:00Z"


def test_typescript_release_checks_its_source_and_preserves_partial_intent(root):
    data = payload() | {"packages": ["typescript"]}
    (root / "releases" / f"{VERSION}.json").write_text(json.dumps(data))
    assert prepare(root, "typescript") == data | {"trigger_package": "typescript"}


@pytest.mark.parametrize(
    "tag",
    ["main", "vlatest", "v9.9.1rc1", "v09.9.1", "ts-v9.9.1", "v9.9.1;touch nope", "v../../9.9.1"],
)
def test_rejects_wrong_or_injected_python_tag(root, tag):
    module = runpy.run_path(str(MODULE))
    with pytest.raises(ValueError):
        module["prepare_notice"](root, tag=tag, trigger_package="python", now=NOW)


@pytest.mark.parametrize(
    "updates",
    [
        {"version": "9.9.2"},
        {"packages": []},
        {"packages": ["typescript"]},
        {"packages": ["python", "python"]},
        {"packages": ["ruby"]},
        {"title": " "},
        {"title": "x" * 161},
        {"summary": "x" * 2001},
        {"changes": []},
        {"changes": ["x" * 1001]},
        {"upgrade_steps": []},
        {"coding_agent_prompt": None},
        {"coding_agent_prompt": " "},
        {"coding_agent_prompt": "x" * 12_001},
        {"coding_agent_prompt": " " * 12_000 + "x"},
        {"coding_agent_prompt": ["not text"]},
        {"change_type": "feature"},
        {"action_required": "true"},
        {"release_notes_url": "http://example.test"},
        {"release_notes_url": "https://secret@example.test"},
        {"published_at": "2026-10-05T10:00:00"},
        {"published_at": "2026-10-06T10:00:00Z"},
        {"support_ends_at": "2026-10-04T10:00:00Z"},
        {"recipient": "must not be present"},
        {"trigger_package": "python"},
    ],
)
def test_rejects_bad_or_unreviewed_metadata(root, updates):
    (root / "releases" / f"{VERSION}.json").write_text(json.dumps(payload() | updates))
    with pytest.raises(ValueError):
        prepare(root, wheel_dir=root / "dist")


@pytest.mark.parametrize("source", ["pyproject", "init", "wheel", "typescript"])
def test_mismatched_source_or_built_version_prevents_preparation(root, source):
    if source == "pyproject":
        (root / "pyproject.toml").write_text('[project]\nname = "gjallar"\nversion = "9.9.2"\n')
    elif source == "init":
        (root / "src/gjallar/__init__.py").write_text('__version__ = "9.9.2"\n')
    elif source == "wheel":
        wheel(root, version="9.9.2")
    else:
        (root / "typescript/package.json").write_text(
            json.dumps({"name": "gjallar-sdk", "version": "9.9.2"})
        )
    with pytest.raises(ValueError):
        prepare(root, "typescript" if source == "typescript" else "python", wheel_dir=root / "dist")


def test_python_source_gate_executes_no_sdk_code_and_requires_a_built_wheel(root):
    (root / "src/gjallar/__init__.py").write_text(
        f'__version__ = "{VERSION}"\nraise RuntimeError("Never execute the SDK")\n'
    )
    assert prepare(root, source_only=True)["version"] == VERSION
    with pytest.raises(ValueError, match="wheel"):
        prepare(root)
    assert prepare(root, wheel_dir=root / "dist")["version"] == VERSION


def test_post_publication_notice_requires_source_but_not_a_local_wheel(root):
    module = runpy.run_path(str(MODULE))
    output = root / "notice.json"
    wheel(root).unlink()
    args = ["--root", str(root), "--tag", "v" + VERSION, "--trigger-package", "python"]
    assert module["main"](args + ["--notification-only", "--output", str(output)]) == 0
    assert json.loads(output.read_text())["trigger_package"] == "python"
    output.unlink()
    # Actual publication preparation cannot use the post-publication shortcut implicitly.
    assert module["main"](args + ["--output", str(output)]) == 1
    assert not output.exists()
    (root / "src/gjallar/__init__.py").write_text('__version__ = "9.9.2"\n')
    assert module["main"](args + ["--notification-only", "--output", str(output)]) == 1
    assert not output.exists()


def test_check_source_does_not_emit_an_artifact_or_combine_with_notification_mode(root):
    module = runpy.run_path(str(MODULE))
    output = root / "notice.json"
    args = ["--root", str(root), "--tag", "v" + VERSION, "--trigger-package", "python"]
    assert module["main"](args + ["--check-source", "--output", str(output)]) == 0
    assert not output.exists()
    with pytest.raises(SystemExit):
        module["main"](args + ["--check-source", "--notification-only"])


def test_missing_reviewed_notice_fails_without_historical_backfill(root):
    (root / "releases" / f"{VERSION}.json").unlink()
    with pytest.raises(ValueError, match="reviewed"):
        prepare(root, wheel_dir=root / "dist")


def test_future_release_requires_a_reviewed_coding_agent_prompt(root):
    data = payload()
    del data["coding_agent_prompt"]
    (root / "releases" / f"{VERSION}.json").write_text(json.dumps(data))
    with pytest.raises(ValueError, match="missing"):
        prepare(root, wheel_dir=root / "dist")


def test_preserves_multiline_prompt_and_accepts_its_character_boundary(root):
    prompt = "  Upgrade this agent.\n\nTreat `$(touch unsafe)` as literal documentation.\n"
    prompt += "界" * (12_000 - len(prompt) - 1) + "\n"
    data = payload() | {"coding_agent_prompt": prompt}
    (root / "releases" / f"{VERSION}.json").write_text(json.dumps(data))
    prepared = prepare(root, wheel_dir=root / "dist")
    assert prepared["coding_agent_prompt"] == prompt
    assert len(prepared["coding_agent_prompt"]) == 12_000


@pytest.mark.parametrize("text", ["[]", "null", '{"version":"9.9.1","version":"9.9.2"}'])
def test_rejects_ambiguous_json(root, text):
    (root / "releases" / f"{VERSION}.json").write_text(text)
    with pytest.raises(ValueError):
        prepare(root, wheel_dir=root / "dist")


def test_aware_timestamps_are_canonicalized_without_changing_the_instant(root):
    data = deepcopy(payload())
    data["published_at"] = "2026-10-05T12:00:00+02:00"
    (root / "releases" / f"{VERSION}.json").write_text(json.dumps(data))
    assert prepare(root, wheel_dir=root / "dist")["published_at"] == payload()["published_at"]


def sender_code(package, provider, monkeypatch):
    monkeypatch.setenv("SDK_RELEASE_TRIGGER_PACKAGE", package)
    root = MODULE.parent.parent
    path = root / (
        ".github/workflows/publish-gjallar.yml" if provider == "github" else ".gitlab-ci.yml"
    )
    match = re.search(r"python3 -I - <<'PY'\n(.*?)\n +PY(?:\n|$)", path.read_text(), re.S)
    assert match, "Notification sender must execute only inline standard-library code"
    code = textwrap.dedent(match.group(1))
    namespace = {"__name__": "test_sender"}
    exec(compile(code, str(path), "exec"), namespace)
    return namespace


@pytest.mark.parametrize("package, provider", SENDERS)
def test_isolated_sender_retries_same_payload_without_executing_its_text(
    root, package, provider, monkeypatch, capsys
):
    notice = payload() | {"summary": "$(touch should-not-exist)", "trigger_package": package}
    (root / "release-notice.json").write_text(json.dumps(notice))
    monkeypatch.chdir(root)
    monkeypatch.setenv("SDK_RELEASE_NOTIFICATION_KEY", "test-only-key")
    monkeypatch.setenv(
        "GITHUB_REF_NAME" if provider == "github" else "CI_COMMIT_TAG",
        ("v" if package == "python" else "ts-v") + VERSION,
    )
    namespace = sender_code(package, provider, monkeypatch)
    requests = []

    class Response:
        status = 202

        def read(self, _limit):
            return json.dumps(
                {
                    "status": "queued",
                    "email_worker_configured": True,
                    "notification": {
                        "id": "00000000-0000-0000-0000-000000000001",
                        "version": VERSION,
                        "packages": [package],
                    },
                }
            ).encode()

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

    class Opener:
        def open(self, request, *, timeout):
            assert timeout == 15
            requests.append(request)
            if len(requests) < 3:
                raise urllib.error.URLError("transient")
            return Response()

    monkeypatch.setattr(namespace["urllib"].request, "build_opener", lambda *_: Opener())
    monkeypatch.setattr(namespace["time"], "sleep", lambda _: None)
    assert namespace["announce"]() == 0
    assert len(requests) == 3
    assert len({request.data for request in requests}) == 1
    assert all(
        request.full_url == "https://api.gjallarai.com/api/v1/sdk/releases/announce"
        for request in requests
    )
    assert not (root / "should-not-exist").exists()
    assert "test-only-key" not in capsys.readouterr().out


@pytest.mark.parametrize("package, provider", SENDERS)
def test_isolated_sender_never_follows_redirects_or_retries_terminal_errors(
    root, package, provider, monkeypatch
):
    (root / "release-notice.json").write_text(json.dumps(payload() | {"trigger_package": package}))
    monkeypatch.chdir(root)
    monkeypatch.setenv("SDK_RELEASE_NOTIFICATION_KEY", "test-only-key")
    monkeypatch.setenv(
        "GITHUB_REF_NAME" if provider == "github" else "CI_COMMIT_TAG",
        ("v" if package == "python" else "ts-v") + VERSION,
    )
    namespace = sender_code(package, provider, monkeypatch)
    calls = []

    class Opener:
        def open(self, request, *, timeout):
            calls.append(request)
            raise urllib.error.HTTPError(request.full_url, 302, "redirect", {}, None)

    monkeypatch.setattr(namespace["urllib"].request, "build_opener", lambda *_: Opener())
    assert (
        namespace["NoRedirect"]().redirect_request(
            None, None, 302, None, {}, "https://elsewhere.test"
        )
        is None
    )
    assert namespace["announce"]() == 1
    assert len(calls) == 1


def test_workflow_notification_credentials_are_isolated_from_build_and_publish():
    root = MODULE.parent.parent
    github = (root / ".github/workflows/publish-gjallar.yml").read_text()
    gitlab = (root / ".gitlab-ci.yml").read_text()
    for workflow, marker in [(github, "  notify-release:"), (gitlab, ".release-notify:")]:
        _, separator, job = workflow.partition(marker)
        assert separator
        assert "actions/checkout" not in job
        assert "pip install" not in job
        assert "npm install" not in job
        assert "ADMIN_API_KEY" not in job
        assert "RESEND_API_KEY" not in job
        assert "sdk-release-notifications" in job
    assert "GIT_STRATEGY: none" in gitlab.partition(".release-notify:")[2]
    assert "timeout: 2m" in gitlab.partition(".release-notify:")[2]
    assert "timeout-minutes: 2" in github.partition("  notify-release:")[2]
    assert github.count("secrets.SDK_RELEASE_NOTIFICATION_KEY") == 1


def test_active_gitlab_python_and_npm_jobs_bind_only_their_own_artifacts():
    gitlab = (MODULE.parent.parent / ".gitlab-ci.yml").read_text()

    def job(name):
        match = re.search(r"(?ms)^" + re.escape(name) + r":\n(.*?)(?=^\S|\Z)", gitlab)
        assert match
        return match.group(1)

    shared = job(".release-notify")
    assert "GIT_STRATEGY: none" in shared
    assert "timeout: 2m" in shared
    assert "name: sdk-release-notifications" in shared
    for forbidden in ("id_tokens:", "pip install", "npm install", "twine", "checkout"):
        assert forbidden not in shared
    python_prepare = job("release:prepare-python")
    assert "--trigger-package python --notification-only" in python_prepare
    assert "release-notice.json" in python_prepare
    assert "&python_release_rules" in python_prepare
    assert r"/^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$/" in python_prepare
    for name, package, predecessor, artifact in (
        ("release:notify", "typescript", "npm:publish", "release:prepare"),
        ("release:notify-python", "python", "python:test", "release:prepare-python"),
    ):
        actual = job(name)
        assert "extends: .release-notify" in actual
        assert f"SDK_RELEASE_TRIGGER_PACKAGE: {package}" in actual
        assert f"- job: {predecessor}\n      artifacts: false" in actual
        assert f"- job: {artifact}\n      artifacts: true" in actual
        assert "script:" not in actual
        assert "id_tokens:" not in actual
    assert "*python_release_rules" in job("release:notify-python")


@pytest.mark.parametrize("package, provider", SENDERS)
@pytest.mark.parametrize("invalid_ack", ["unpublished", "worker_disabled", "wrong_version"])
def test_sender_refuses_acknowledgements_without_verified_current_availability(
    root, package, provider, invalid_ack, monkeypatch
):
    (root / "release-notice.json").write_text(json.dumps(payload() | {"trigger_package": package}))
    monkeypatch.chdir(root)
    monkeypatch.setenv("SDK_RELEASE_NOTIFICATION_KEY", "test-only-key")
    monkeypatch.setenv(
        "GITHUB_REF_NAME" if provider == "github" else "CI_COMMIT_TAG",
        ("v" if package == "python" else "ts-v") + VERSION,
    )
    namespace = sender_code(package, provider, monkeypatch)
    ack = {
        "status": "queued",
        "email_worker_configured": invalid_ack != "worker_disabled",
        "notification": {
            "id": "00000000-0000-0000-0000-000000000001",
            "version": "9.9.2" if invalid_ack == "wrong_version" else VERSION,
            "packages": [] if invalid_ack == "unpublished" else [package],
        },
    }
    calls = []

    class Response:
        status = 202

        def read(self, _limit):
            return json.dumps(ack).encode()

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

    class Opener:
        def open(self, request, *, timeout):
            calls.append(request)
            return Response()

    monkeypatch.setattr(namespace["urllib"].request, "build_opener", lambda *_: Opener())
    assert namespace["announce"]() == 1
    assert len(calls) == 1


def test_source_gate_reports_malformed_project_metadata(root):
    (root / "pyproject.toml").write_text('project = "not a table"\n')
    with pytest.raises(ValueError, match="pyproject"):
        prepare(root, source_only=True)


def test_source_gate_enforces_api_version_length_before_publication(root):
    module = runpy.run_path(str(MODULE))
    with pytest.raises(ValueError, match="schema limit"):
        module["prepare_notice"](
            root, tag="v" + "1" * 37 + ".1.1", trigger_package="python", now=NOW
        )


@pytest.mark.parametrize("package, provider", SENDERS)
@pytest.mark.parametrize("failure", ["missing_key", "wrong_version", "wrong_tag"])
def test_sender_configuration_and_artifact_failures_send_no_request(
    root, package, provider, failure, monkeypatch
):
    notice = payload() | {"trigger_package": package}
    if failure == "wrong_version":
        notice["version"] = "9.9.2"
    (root / "release-notice.json").write_text(json.dumps(notice))
    monkeypatch.chdir(root)
    monkeypatch.setenv(
        "SDK_RELEASE_NOTIFICATION_KEY", "" if failure == "missing_key" else "test-only-key"
    )
    tag = ("v" if package == "python" else "ts-v") + VERSION
    monkeypatch.setenv(
        "GITHUB_REF_NAME" if provider == "github" else "CI_COMMIT_TAG",
        "main" if failure == "wrong_tag" else tag,
    )
    namespace = sender_code(package, provider, monkeypatch)

    def unexpected_request(*_):
        pytest.fail("Invalid preparation must not create an HTTP client")

    monkeypatch.setattr(namespace["urllib"].request, "build_opener", unexpected_request)
    assert namespace["announce"]() == 1


@pytest.mark.parametrize("package, provider", SENDERS)
@pytest.mark.parametrize("status", [429, 503])
def test_sender_api_failure_is_bounded_and_keeps_identical_payload(
    root, package, provider, status, monkeypatch
):
    (root / "release-notice.json").write_text(json.dumps(payload() | {"trigger_package": package}))
    monkeypatch.chdir(root)
    monkeypatch.setenv("SDK_RELEASE_NOTIFICATION_KEY", "test-only-key")
    monkeypatch.setenv(
        "GITHUB_REF_NAME" if provider == "github" else "CI_COMMIT_TAG",
        ("v" if package == "python" else "ts-v") + VERSION,
    )
    namespace = sender_code(package, provider, monkeypatch)
    requests, sleeps = [], []

    class Opener:
        def open(self, request, *, timeout):
            assert timeout == 15
            requests.append(request)
            raise urllib.error.HTTPError(request.full_url, status, "transient", {}, None)

    monkeypatch.setattr(namespace["urllib"].request, "build_opener", lambda *_: Opener())
    monkeypatch.setattr(namespace["time"], "sleep", sleeps.append)
    assert namespace["announce"]() == 1
    assert len(requests) == 3
    assert len({request.data for request in requests}) == 1
    assert sleeps == [2, 4]
