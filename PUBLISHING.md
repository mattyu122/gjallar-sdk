# Publishing `gjallar`

## Mandatory operator email and console notification

For every production SDK release, apply
[gjallar-sdk-release](docs/skills/gjallar-sdk-release/SKILL.md). Prepare the
canonical release notice and operator email before publishing, verify the package
is actually installable, then publish the detailed notice to the console's
Notifications tab and send email to current registered operators. Retain separate
console and email evidence. Routine fixes require both channels. Combine Python/npm updates
when both are available; if publication is partial, state that truthfully and
track the remaining announcement. Include version, affected versions, change
type, full details, upgrade steps, support deadline when applicable, and owned
deployment status (Unknown without runtime evidence). Unsent, failed, or unknown notifications
remain outstanding release work. Local installs and TestPyPI rehearsals do not
trigger production announcements. See the skill for recipient ownership,
deduplication, retries, and separate deployment authorization.

Production workflows now require a reviewed `releases/X.Y.Z.json` and notify
the API through a separate job after actual package publication. See
[release records and CI configuration](releases/README.md). The API queues a
private Resend email from the same console notice; a queued acknowledgement is
not proof of delivery. Activate migration 00081, the verified sending domain,
provider secrets and isolated CI credential before the next production release.
The sibling API's `docs/operations/sdk-release-emails.md` documents setup and
recovery. Installing these changes does not announce historical versions.

Four paths, each addressing a different stage of the lifecycle. Pick the
fastest one that answers your question and move on. All commands run from
the **repo root** (this is the standalone `gjallar` repo — the package lives
at the root, not under `packages/`).

| Path | When to use | Time |
|------|-------------|------|
| [1. Local editable install](#1-local-editable-install) | "I want to test my own changes right now" | 30 sec |
| [2. Build a wheel](#2-build-a-wheel) | "I want to install on another machine without PyPI" | 2 min |
| [3. Publish to TestPyPI](#3-publish-to-testpypi) | Dress rehearsal before the real release | 5 min |
| [4. Publish to PyPI](#4-publish-to-pypi-real) | Ship a release to the world | 5 min + 1× setup |

Plus: [active GitLab notifications and optional GitHub publication](#5-active-gitlab-python-notifications-and-optional-github-publication).

---

## 1. Local editable install

The fastest way to run the library you just edited, in a fresh venv:

```bash
uv venv --python 3.11
uv pip install -e ".[dev]"
```

`-e` means **editable** — changes to the source tree take effect on the
next `import` without re-installing.

Verify:

```bash
.venv/bin/gjallar --version            # → gjallar 0.11.0
.venv/bin/python -c "import gjallar; print(gjallar.__file__)"
# → .../gjallar-sdk/src/gjallar/__init__.py
```

---

## 2. Build a wheel

A wheel is a self-contained `.whl` archive you can `pip install` on any
Python 3.11+ machine. No PyPI account needed.

```bash
python3 -m pip install --upgrade build   # one-time
python3 -m build
# → dist/gjallar-0.11.0-py3-none-any.whl
# → dist/gjallar-0.11.0.tar.gz
```

Install the wheel anywhere:

```bash
pip install dist/gjallar-0.11.0-py3-none-any.whl
gjallar --version
```

---

## 3. Publish to TestPyPI

[TestPyPI](https://test.pypi.org/) is a separate instance that accepts
arbitrary uploads. Use it to dress-rehearse before the real release.

### One-time setup

Configure OIDC Trusted Publishing for the `testpypi` environment (see
section 5), or create an API token at
https://test.pypi.org/manage/account/token/.

### Build + upload (token path)

```bash
rm -rf dist/
python3 -m build
python3 -m pip install --upgrade twine
python3 -m twine upload \
  --repository-url https://test.pypi.org/legacy/ \
  -u __token__ -p '<your-testpypi-token>' \
  dist/*
```

Install from TestPyPI (deps come from real PyPI):

```bash
pip install \
  --index-url https://test.pypi.org/simple/ \
  --extra-index-url https://pypi.org/simple/ \
  gjallar
```

---

## 4. Publish to PyPI (real)

**Use the active publication and notification sequence in section 5.** Explicit upload:

Manual publication still requires the reviewed `releases/X.Y.Z.json`, exact
production version tag, and source/wheel preparation described in
[release records](releases/README.md). Run those checks before uploading.
Uploading with Twine does not run a notification job. After verifying the
published version in PyPI, submit the unchanged prepared announcement through
the controlled API announcement path and verify console visibility and email
outcomes. The release remains incomplete until those steps are recorded; do
not republish a package to recover its notifications.

```bash
rm -rf dist/
python3 -m build
python3 -m twine upload -u __token__ -p '<your-pypi-token>' dist/*
```

Once uploaded:

```bash
pip install gjallar
gjallar --version
```

---

## 5. Active GitLab Python notifications and optional GitHub publication

The active repository is GitLab. Its Python path automates notification after
explicit PyPI publication; it does not introduce a PyPI publisher. Prepare the
reviewed release record and validate source/wheel identity before the authorized
Twine upload. Verify the exact version is available, then push its reviewed
`vX.Y.Z` production tag to GitLab to run source checks, the Python test matrix,
and the isolated console/email notification job. Follow
[the published-first/tag-second sequence](releases/README.md). Tagging before
publication fails notification until registry availability is verified; retry
that notification job with unchanged reviewed content afterwards.

GitHub Actions is an optional publication path for an accessible, configured
mirror. Configure its trusted publisher and notification environment before
using it; its workflow is not executed by GitLab.

The repo ships a workflow at
[`.github/workflows/publish-gjallar.yml`](.github/workflows/publish-gjallar.yml)
that builds and publishes on git tag `v*`. Uses **Trusted Publishing
(OIDC)** — no long-lived PyPI tokens in GitHub secrets.

### One-time PyPI setup

1. Go to https://pypi.org/manage/account/publishing/
2. Click "Add a new pending publisher"
3. Fill in:
   - **PyPI Project Name**: `gjallar`
   - **Owner**: your GitHub org/username
   - **Repository name**: `gjallar-sdk`
   - **Workflow name**: `publish-gjallar.yml`
   - **Environment name**: `pypi`
4. Save. No secrets needed.

### Release a version

```bash
# 1. Bump version in both places:
#      pyproject.toml          → version = "0.11.1"
#      src/gjallar/__init__.py    → __version__ = "0.11.1"

# 2. Commit + push
git add pyproject.toml src/gjallar/__init__.py
git commit -m "gjallar 0.11.1 — <one-line summary>"
git push

# 3. Tag and push the tag — this triggers the workflow
git tag -a v0.11.1 -m "gjallar 0.11.1"
git push --tags
```

On success the package is live on PyPI within ~2 minutes.

---

## Version policy

`gjallar` follows [semver](https://semver.org/):

- **Patch** (`0.11.0 → 0.11.1`) — bugfix, no API changes
- **Minor** (`0.11.0 → 0.12.0`) — new features, backwards-compatible
- **Major** (`0.x.y → 1.0.0`) — breaking API changes

The Gjallar protocol has its own version field in the agent card
(`"gjallar": "1.0"`). Library version and protocol version are separate.

---

## Package metadata: every outward link must be publicly reachable

The source repos are private. A registry page is read by strangers who will
never have access to them, so a link to GitLab or GitHub is not a link — it
is a redirect to a sign-in wall. Both registries now point only at surfaces
anyone can open:

| Field | Python (`pyproject.toml`) | TypeScript (`typescript/package.json`) |
|-------|---------------------------|----------------------------------------|
| Home | `Homepage = https://gjallarai.com` | `"homepage": "https://gjallarai.com/docs"` |
| Docs | `Documentation = https://gjallarai.com/docs` | (npm has one slot; it holds the docs URL) |
| Issues | — | `"bugs": "https://discord.gg/67s9BCQWe2"` |
| Source | deliberately absent | deliberately absent |

Check this table whenever you touch either file, and change both together.
This drifted once: `pyproject.toml` had the rule written into a comment
beside the fields, npm's `package.json` is strict JSON and could not carry
that comment, so it kept `repository`, `homepage` and `bugs` pointing at
`gitlab.com/agentstore/gjallar-sdk` long after PyPI was fixed. Every
TypeScript developer who clicked Homepage or Repository on npmjs.com landed
on `gitlab.com/users/sign_in`. The rule now lives here, outside both files,
because that is the only place that governs both.

Do not restore `repository` to point at a private remote. Add one back the
day a public mirror exists, in both files at once.

---

## Testing before you release

Always run the full test suite in a fresh venv before tagging.

```bash
python3 -m pytest tests/ -q
# → 389 passed
```

And smoke-test the CLI:

```bash
rm -rf /tmp/gjallar-smoke && mkdir /tmp/gjallar-smoke && cd /tmp/gjallar-smoke
gjallar init --name "Smoke" --description "smoke test" \
  --capabilities "x" --framework custom --dir smoke
ls smoke/   # → gjallar_deploy.py, requirements.txt, Dockerfile, .env.example, .gitignore, README.md
```

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `pip` resolves `gjallar` to an old checkout on sys.path | Duplicate `gjallar` somewhere on `sys.path` | `uv pip uninstall gjallar`, then reinstall `-e .` |
| `twine upload` rejects `400` "filename already used" | PyPI forbids re-uploading the same version | Bump the version |
| TestPyPI install fails on `fastapi` | TestPyPI doesn't mirror all wheels | Add `--extra-index-url https://pypi.org/simple/` |
| GitHub Actions OIDC fails "Trusted publisher not configured" | PyPI pending-publisher not set up | See section 5 |

---

## Quick cheat sheet

```bash
# Build + test locally:
rm -rf dist/ && python3 -m build && python3 -m pytest tests/ -q

# Install the fresh wheel anywhere:
pip install dist/*.whl

# Publish (automated):
git tag -a v0.11.1 -m "..." && git push --tags
```
