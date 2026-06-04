# Publishing `gjall`

Four paths, each addressing a different stage of the lifecycle. Pick the
fastest one that answers your question and move on.

| Path | When to use | Time |
|------|-------------|------|
| [1. Local editable install](#1-local-editable-install) | "I want to test my own changes right now" | 30 sec |
| [2. Build a wheel](#2-build-a-wheel) | "I want to install on another machine without PyPI" | 2 min |
| [3. Publish to TestPyPI](#3-publish-to-testpypi) | Dress rehearsal before the real release | 5 min |
| [4. Publish to PyPI](#4-publish-to-pypi-real) | Ship v0.1.0 to the world | 5 min + 1× setup |

Plus: [automated release via GitHub Actions](#5-automated-release-via-github-actions).

---

## 1. Local editable install

The fastest way to run the library you just edited. Works against any
existing virtualenv — in this repo, `apps/api/.venv` already has the
library installed this way.

```bash
# From the monorepo root:
uv pip install --python apps/api/.venv/bin/python3 \
               -e packages/gjall

# Or with plain pip (if your venv has pip):
source apps/api/.venv/bin/activate
pip install -e packages/gjall
```

`-e` means **editable** — changes to the source tree take effect on the
next `import` without re-installing. Great for iterating on the library
while testing against real agents.

Verify:

```bash
source apps/api/.venv/bin/activate
gjall --version            # → gjall 0.1.0
python -c "import gjall; print(gjall.__file__)"
# → .../packages/gjall/src/gjall/__init__.py
```

To clean install into a brand-new venv:

```bash
python3 -m venv /tmp/gjall-test
source /tmp/gjall-test/bin/activate
pip install -e packages/gjall
gjall init                 # scaffold a test agent anywhere
```

---

## 2. Build a wheel

A wheel is a self-contained `.whl` archive you can `pip install` on any
Python 3.11+ machine. No PyPI account needed. Good for sharing with a
coworker before public release, or for installing on a locked-down host
that blocks PyPI.

```bash
cd packages/gjall
python3 -m pip install --upgrade build   # one-time
python3 -m build
# → dist/gjall-0.1.0-py3-none-any.whl
# → dist/gjall-0.1.0.tar.gz
```

Install the wheel anywhere:

```bash
pip install /path/to/gjall-0.1.0-py3-none-any.whl
gjall --version            # → gjall 0.1.0
```

Share it:

```bash
scp dist/gjall-0.1.0-py3-none-any.whl coworker@machine:/tmp/
# coworker runs: pip install /tmp/gjall-0.1.0-py3-none-any.whl
```

---

## 3. Publish to TestPyPI

[TestPyPI](https://test.pypi.org/) is a separate PyPI instance that
accepts arbitrary uploads and never counts as "real." Use it to
dress-rehearse the publish flow before the real release.

### One-time setup

1. Create an account at https://test.pypi.org/account/register/
2. Verify your email
3. Create an API token at https://test.pypi.org/manage/account/token/
   - Scope: "Entire account" (easiest for the first release), then
     narrow to the project after the first upload
4. Copy the token (starts with `pypi-...`) and keep it available

### Build + upload

```bash
cd packages/gjall
rm -rf dist/
python3 -m build
python3 -m pip install --upgrade twine
python3 -m twine upload \
  --repository-url https://test.pypi.org/legacy/ \
  -u __token__ \
  -p '<your-testpypi-token>' \
  dist/*
```

Install from TestPyPI:

```bash
pip install \
  --index-url https://test.pypi.org/simple/ \
  --extra-index-url https://pypi.org/simple/ \
  gjall
```

The `--extra-index-url` pulls deps (fastapi, uvicorn, etc.) from real
PyPI because TestPyPI doesn't have all the dependency wheels.

---

## 4. Publish to PyPI (real)

### One-time setup

1. Create an account at https://pypi.org/account/register/
2. Verify your email + enable 2FA (mandatory for new packages)
3. Create an API token at https://pypi.org/manage/account/token/

### First release

```bash
cd packages/gjall
rm -rf dist/
python3 -m build
python3 -m twine upload \
  -u __token__ \
  -p '<your-pypi-token>' \
  dist/*
```

Once uploaded, the package is live:

```bash
pip install gjall
gjall --version            # → gjall 0.1.0
```

### Subsequent releases

1. Bump version in `packages/gjall/pyproject.toml` and
   `packages/gjall/src/gjall/__init__.py`
2. `git tag -a v0.1.1 -m "0.1.1 — …"` and `git push --tags`
3. Build and upload:
   ```bash
   rm -rf dist/ && python3 -m build && python3 -m twine upload dist/*
   ```

After first publish, **prefer the automated workflow** in section 5.

---

## 5. Automated release via GitHub Actions

The repo ships a workflow at
[`.github/workflows/publish-gjall.yml`](../../.github/workflows/publish-gjall.yml)
that builds and publishes on git tag `v*`. Uses **Trusted Publishing
(OIDC)** so there are no long-lived PyPI tokens in GitHub secrets.

### One-time PyPI setup

1. Go to https://pypi.org/manage/account/publishing/
2. Click "Add a new pending publisher"
3. Fill in:
   - **PyPI Project Name**: `gjall`
   - **Owner**: your GitHub org/username
   - **Repository name**: this repo's name
   - **Workflow name**: `publish-gjall.yml`
   - **Environment name**: `pypi`
4. Save

That's the whole auth setup. No secrets in GitHub.

### Release a version

```bash
# 1. Bump version in both places
#    packages/gjall/pyproject.toml       → version = "0.1.1"
#    packages/gjall/src/gjall/__init__.py → __version__ = "0.1.1"

# 2. Commit + push
git add packages/gjall
git commit -m "gjall 0.1.1 — <one-line summary>"
git push

# 3. Tag and push the tag — this triggers the workflow
git tag -a v0.1.1 -m "gjall 0.1.1"
git push --tags
```

Watch the workflow at
`https://github.com/<your-org>/<repo>/actions`.

On success, the package is live on PyPI within ~2 minutes.

---

## Version policy

`gjall` follows [semver](https://semver.org/):

- **Patch** (`0.1.0 → 0.1.1`) — bugfix, no API changes
- **Minor** (`0.1.0 → 0.2.0`) — new features, backwards-compatible
- **Major** (`0.x.y → 1.0.0`) — breaking API changes

The Gjall protocol itself has its own version field in the agent card
(`"gjall": "1.0"`). Library version and protocol version are
separate; a library can speak multiple protocol versions.

---

## Testing before you release

Always run the full test suite in the fresh venv before tagging.

```bash
cd packages/gjall
python3 -m pytest tests/ -q
# → 49 passed
```

And smoke-test the CLI:

```bash
rm -rf /tmp/gjall-smoke && mkdir /tmp/gjall-smoke && cd /tmp/gjall-smoke
gjall init --name "Smoke" --description "smoke test" \
  --capabilities "x" --provider custom --dir smoke
ls smoke/                     # → main.py, requirements.txt, Dockerfile, .env.example, .gitignore, README.md
```

And `gjall wrap` for the existing-agent path:

```bash
cd /tmp/gjall-smoke && mkdir -p wrap-test && cd wrap-test
touch requirements.txt
gjall wrap --framework google-adk --name "Test" \
  --description "t" --capabilities "x"
cat gjall_deploy.py        # should contain from gjall import serve
```

If both succeed, you're clear to release.

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `uv pip install -e .` replaces the new build with an old one | Multiple installs conflict | `uv pip uninstall gjall`, then `uv pip install -e packages/gjall` |
| `pip` resolves `gjall` to an older checkout on sys.path | Duplicate `gjall` package somewhere on `sys.path` | `uv pip uninstall gjall` to clear, then reinstall from `packages/gjall` only |
| `twine upload` rejects `400 Bad Request` with "filename has already been used" | PyPI doesn't allow re-uploading the same version | Bump the version |
| TestPyPI install fails on `fastapi` | TestPyPI doesn't mirror all wheels | Add `--extra-index-url https://pypi.org/simple/` |
| GitHub Actions OIDC fails with "Trusted publisher not configured" | PyPI pending-publisher not set up | See section 5 — add pending publisher at pypi.org |

---

## Quick cheat sheet

```bash
# Build + test locally:
cd packages/gjall && rm -rf dist/ && python3 -m build && python3 -m pytest tests/ -q

# Install the fresh wheel anywhere:
pip install packages/gjall/dist/*.whl

# Publish v0.1.x to PyPI (manual):
python3 -m twine upload dist/*

# Publish v0.1.x to PyPI (automated):
git tag -a v0.1.1 -m "..." && git push --tags
```
