# Reviewed SDK release notices

Before a future production SDK release, copy `example.json` to
`releases/X.Y.Z.json` and replace every placeholder with reviewed release data.
The example deliberately fails production validation. No historical release
record is inferred or supplied; existing tags without a reviewed record cannot
be replayed through the new publication workflow.

The exact version must match the production tag and source package. Python
publication checks `vX.Y.Z`, `pyproject.toml`, `src/gjallar/__init__.py`, and the
built wheel's metadata. npm publication checks `ts-vX.Y.Z` and
`typescript/package.json`. Manual production PyPI dispatch must select the
exact version tag. TestPyPI rehearsals do not require or announce a release.

## Required coding-agent upgrade prompt

Every future release record requires a nonblank `coding_agent_prompt` of at most
12,000 Unicode characters. This is reviewed plain text, preserved across both
publication paths and retries. The preparation gate rejects a missing, null,
blank or oversized prompt. API/web readers still support historical notices
without one; do not modify existing immutable release records as a backfill.

Write a self-contained prompt developers can copy from the email or the console
Notifications detail into their coding agent. Bind it to the exact release,
applicable package names, actual changes, affected versions or unknown, relevant
migration steps, and official release-specific notes. Include a real deadline
only when one exists. The API verifies actual package availability separately:
write any ecosystem commands conditionally so partial releases cannot recommend
an unpublished package. Do not claim that every agent needs source changes.

Instruct the coding agent to inspect the existing agent and instructions, use
its package manager, update manifests/lockfiles/build pins together, preserve
identity/business logic/security and unrelated edits, apply relevant migrations,
run tests/builds/protocol checks, refresh `gjallar-agent`, and report deployment
and rollback steps. Do not embed credentials, private operator inventories, or
commands that commit/push/register/deploy without the developer's authorization.
The developer skill is [gjallar-agent](../skills/gjallar-agent/SKILL.md), not the
maintainer-only `gjallar-sdk-release` procedure.

Rollout order: apply API migration 00082, deploy the matching API and web
notification consumers, then enable this required field in SDK release CI.
An older API rejects the new field; do not publish a release through mismatched
notification builds. This documentation/tooling change does not require a
runtime version bump. The updated bundled developer skill reaches installed
packages with the next authorized SDK release; installed copies must be
refreshed from that package or manually from the reviewed source.

## Active GitLab publication and notification paths

- TypeScript: push the reviewed `ts-vX.Y.Z` production tag to GitLab. The
  existing npm Trusted Publishing job publishes its tested tarball, then the
  isolated notification job consumes that tag's reviewed JSON artifact.
- Python: publish the exact package to PyPI through the authorized explicit
  Twine process first. Verify it is publicly installable, then push the reviewed
  `vX.Y.Z` production tag to GitLab. `release:prepare-python` checks source
  identity and prepares the reviewed notice; `release:notify-python` runs after
  the Python test matrix and asks the API to verify registry availability and
  queue console/email notifications. GitLab does not publish Python packages.
  A prematurely pushed tag cannot announce an unpublished package: its
  notification job fails registry verification. After publication is verified,
  retry the notification job with the same artifact; do not push a new tag or
  republish a package merely to retry notification.

This post-publication Python path uses explicit `--notification-only`: it binds
its notice to the exact tag and source version without requiring a local wheel.
The API proves the exact version is available in PyPI, not that an uploaded
wheel is byte-for-byte identical to a local build. Verify the actual distribution
as part of explicit publishing. The optional GitHub publisher still requires
built-wheel metadata verification before uploading and has its own notification
job; it requires a configured, accessible mirror and secrets.

Use one reviewed record for both ecosystems at the same version. `packages`
lists intended availability; it must include the ecosystem currently being
published. The server independently checks the registries and announces only
packages actually available at that exact version. Only a registry 404 means
the other package is pending. Other registry failures must remain unresolved.
Later availability produces a separate console notice and email only for
previously unannounced package availability.

`published_at` must be an explicit, timezone-aware publication timestamp no
later than preparation. Keep it and the reviewed release content fixed across
both publication paths and retries. Do not generate it from the current job's
time. `support_ends_at` is nullable; provide it only for a real support deadline.
Release notes must use HTTPS without embedded credentials. The API schema's
text/list bounds are enforced before publication. `affected_versions` may be
null when not known; do not invent a range or deployed SDK version.

The credential-free preparation commands are:

```bash
python scripts/prepare_release_notice.py --tag vX.Y.Z --trigger-package python --check-source
python scripts/prepare_release_notice.py --tag vX.Y.Z --trigger-package python --wheel-dir dist/
python scripts/prepare_release_notice.py --tag vX.Y.Z --trigger-package python --notification-only
python scripts/prepare_release_notice.py --tag ts-vX.Y.Z --trigger-package typescript
```

The output is `release-notice.json`, containing the reviewed canonical release
fields plus `trigger_package`. For npm and the optional GitHub publisher, the
production publication job must succeed before its separate notification job
runs. The active GitLab Python path follows the published-first/tag-second
sequence above. Notification jobs consume only this
inert JSON artifact, execute inline standard-library code, follow no redirects,
and post to the fixed production API. They do not check out the SDK, install
packages, execute tests, or receive Resend credentials or operator addresses.

## Credential configuration

The API owns Resend credentials, its verified sender, recipient selection,
delivery ledger, and delivery reconciliation. Configure the dedicated
`SDK_RELEASE_NOTIFICATION_KEY` on the API and in the active CI providers;
never use the broad admin API key for these jobs.

- GitHub: create environment `sdk-release-notifications` with the secret
  `SDK_RELEASE_NOTIFICATION_KEY`, restrict it to authorized production release
  tags, and apply the repository's release approval policy. The workflow reads
  the secret only in the trusted send step, after artifact download.
- GitLab: protect both `v*` and `ts-v*` release tags. Add a masked, protected project variable
  `SDK_RELEASE_NOTIFICATION_KEY`, with environment scope exactly
  `sdk-release-notifications`. Do not use wildcard scope: test and publication
  jobs must not inherit this credential. The notification job has no checkout,
  package installation, or package-publishing OIDC token.

## Outcomes and recovery

A verified `queued` acknowledgement establishes that the API accepted this
release for processing. It is not proof that email was sent or delivered. CI
prints only the public notice ID, version, package availability, and queued
status. The durable API ledger retains provider acceptance, delivery, failure,
exclusions, and uncertain outcomes separately.

The notification job makes at most three identical requests for network
failures, rate limiting, or transient API failures, with 15-second socket waits
and a two-minute ceiling for the whole job. A job timeout leaves notification
outcomes unresolved: inspect the server ledger before retrying. Other HTTP errors and
unverified acknowledgements fail the job without exposing response bodies.
Missing provider/worker configuration leaves notification work pending.
Investigate server state before retrying the notification job; retain the same
metadata artifact and release key. Do not republish SDK packages to retry email.
Expired CI artifacts can be regenerated from the unchanged reviewed record and
exact source/built package after inspecting the existing server state. Invoke
the controlled announcement path for that exact release, rather than inventing
historical records or using a mutable "latest" version.

Operator delivery status is available to release operators through
`GET /api/v1/sdk/releases/{notice_id}/email-status`, authenticated with the
dedicated release key or an administrator. This reports aggregate counts; the
credential and private recipients must never appear in repository files or logs.
