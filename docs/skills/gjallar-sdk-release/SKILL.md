---
name: gjallar-sdk-release
description: Coordinate Gjallar Python and TypeScript SDK releases, mandatory operator email and console notifications with reviewed coding-agent upgrade prompts, and verified deployment updates. Use when publishing or completing a Gjallar SDK release, updating the deployed agent fleet, or recovering pending release notifications.
---

# Gjallar SDK Release

## Required outcome

The owner requires both an operator email announcement and a detailed release
notice in the operator console's Notifications tab for every production SDK
release, including routine fixes. Every future notice includes a reviewed prompt
developers can paste into their coding agent to upgrade their own agent. Use one canonical release announcement for
both channels. Package publication, console visibility and email submission are
separate obligations. Never call the release workflow complete while required
notification work is pending, failed, or of unknown outcome.

This skill documents the workflow. The separate SDK CI and API integration
implements unattended Resend delivery after production publication. It requires
migration 00081, a verified sender, Resend secrets, an enabled production worker
and the isolated CI notification credential. Read `releases/README.md` in the SDK
and `docs/operations/sdk-release-emails.md` in the sibling API. Code and this
skill alone do not establish that those production prerequisites are installed.

The active SDK remote is GitLab. Its npm tag pipeline publishes and then
notifies. For Python, publish the exact reviewed distribution to PyPI through
the authorized explicit process first, verify public availability, then push
its reviewed `vX.Y.Z` production tag to GitLab to trigger the isolated Python
notification job. It validates the tag/source/record and asks the API to check
PyPI; it has no package publisher credentials. Protect both `v*` and `ts-v*`
tags and restrict the shared notification key to its exact environment. A tag
pushed too early fails notification; retry that job with unchanged reviewed
metadata after publication is verified. Never republish to recover email.
The optional GitHub publisher requires an accessible/configured mirror and
its own isolated notification secret; its absence does not disable the active
GitLab post-publication path.

## Scope and authorization

- The owner's standing instruction authorizes release announcement emails to
  registered operators. Do not ask again solely to send those announcements.
- It does not authorize publishing an SDK, committing, pushing, tagging,
  deploying agents, changing credentials, or sending unrelated marketing mail.
  Follow the current user request and each repository's Git/deployment policy.
- Creating or reviewing this skill does not release an SDK or send historical
  announcements. Backfill old releases only when explicitly requested.

## Find the current sources

Resolve the SDK repository from this file's real path. Its root is three
directories above the skill directory; the API, web, and deploy_agents repos are
siblings. Read their applicable instructions before changing them.

- SDK: `AGENTS.md`, `PUBLISHING.md`, Python and TypeScript changelogs, version
  declarations, and the actual publish pipelines. Both packages must share the
  release version and applicable wire behavior.
- API: `COORDINATION.md` for seams, the SDK dev-dependency pin, and
  `scripts/check_sdk_schema.py`. The API's test pin is not an external agent's
  running SDK version.
- Fleet: `deploy_agents/AGENTS.md`, the six requirements files, Dockerfiles,
  tests, and `terraform/scripts/deploy.py`. Recheck live targets before deploying.
- Operators: use current/non-terminal production listings and their authoritative
  `registrant_user_id`, then resolve the account's current verified email.
  Migration 00070 and the registration ownership code explain this identity.
  `contact_email` is the address recorded at submission, not proof of current
  ownership: an operator can change email and an old address can be reassigned.
  Do not use that historical address to expose private deployment details or
  choose notification recipients. Null legacy ownership must be verified/backfilled
  through the existing ownership process or reported as unresolved, not guessed.

Do not scrape Agent Card contact text or trust an apply request's advisory
`contact_email`. The API binds registration to the caller's verified account
email. Reuse the current ownership rules rather than inventing a second set.

## Release sequence

1. Identify the exact version, changes, affected versions, migration steps, and
   any security or support deadline. Distinguish an SDK version from a protocol
   version. Do not assume a `0.x` patch/minor release cannot change behavior.
2. Run the existing SDK gates and required cross-repo checks. Coordinate any
   web/API changes and follow the approved publish order. Do not bump the API
   installation pin until the package is actually available.
3. Prepare the canonical console announcement, operator email and recipient plan
   before publication. Check the console publication path as well as the
   available mail connector or provider and notification ledger. If delivery
   cannot be arranged, surface that outstanding work before calling the release
   ready; do not invent credentials or silently waive the email requirement.
4. After an authorized production publish, verify the exact version is publicly
   installable from PyPI (`gjallar`) and npm (`gjallar-sdk`), using registry
   evidence rather than a source version bump, tag, or successful build alone.
5. Publish the detailed announcement to the console Notifications tab and verify
   that operators can see it. Send the mandatory email from that same release
   record through the configured provider and record both channel outcomes.
   Console publication must not depend on email-provider availability. Apply
   the console, recipient and delivery rules below.
6. Update the API pin and run contract checks when required. Fleet deployment
   follows only under separate deployment authorization.
7. Record package, notification, contract, and deployment outcomes independently
   in the current release evidence. Report any unfinished obligation plainly.

A paired release can use one email when both packages are available. If only
one publishes, do not leave its announcement waiting indefinitely: announce
that package's verified availability, state the other is pending, and track
the outstanding package announcement. When it publishes, send only the new
availability update. Never recommend installing an unpublished version.

## Mandatory developer upgrade prompt

Every future reviewed `releases/X.Y.Z.json` must contain `coding_agent_prompt`,
a nonblank plain-text prompt of at most 12,000 Unicode characters. Prepare and
review it before publication; both SDK preparation and API publication enforce
it for new releases. Historical console records may omit it and must not be
silently rewritten. Read `releases/README.md` for schema and rollout order.

Make the prompt useful when pasted alone into a developer's coding agent:
include the exact version, relevant package names, reviewed release changes,
affected range or unknown, applicable migration instructions, release-specific
HTTPS notes and a deadline only if real. Commands must be conditional on the
package's verified availability; a partial release cannot promise both packages.
Link documentation external developers can access; a private SDK repository
alone is not a usable migration reference. Include the needed migration detail
in the prompt when no public version-specific documentation is available.
Give instructions to inspect the existing project, preserve its agent identity,
business logic and security, update manifests/lockfiles/build pins, adapt only
applicable code, run relevant tests/builds/protocol checks and report any missing
evidence. A source update never proves a running deployment upgraded.

Reference the existing developer skill `$gjallar-agent`, distributed from
`skills/gjallar-agent/SKILL.md` and its identical npm mirror. Update that skill
whenever release changes affect developer upgrade guidance and check both
copies. The CLI's `gjallar skill install` refreshes from the installed package,
not a remote latest skill; explain the need to install the verified target first.
Do not instruct external developers to invoke this maintainer release skill.
Do not include secrets or private account data in shared prompts, or treat a
prompt as permission to commit, push, register or deploy the developer's agent.

Show the full canonical prompt in both HTML/plain-text email and console detail.
Verify console copying preserves its complete multiline content; email needs a
selectable plain-text block and a link to the console copy control. Retry with
unchanged release content. Publishing or sending a notice without its reviewed
prompt leaves the release workflow incomplete.

## Mandatory operator email

- Snapshot current production operators and group their agents by authoritative
  account. Send one private email for that account's new package availability,
  with its relevant agents. Exclude simultaneously verified accounts sharing an
  address as ambiguous; never merge their private inventories or pick one.
  Never expose another operator's address or agent inventory.
- Announce every production release to current operators, even when an update
  is optional, their deployed SDK is unknown, or they use another A2A framework.
  Explain that standard A2A agents may require no Gjallar SDK change.
- Respect existing suppression/preferences and known invalid addresses. Record
  exclusions and missing contacts explicitly; never report universal coverage
  when some operators were excluded or could not be reached.
- Include available package/version(s), a plain description of the changes,
  affected version ranges when known, official release/migration links, exact
  Python/npm upgrade instructions for available packages, and the reminder that
  deployed containers need rebuilding and redeployment.
- Use exact versions, for example `pip install --upgrade gjallar==X.Y.Z` and
  `npm install gjallar-sdk@X.Y.Z`; replace placeholders with the verified release.
  State an action/deadline only when the release actually requires one.
- Distinguish deployment-reported SDK versions, observation time, and unknown
  versions. Neither a CLI installation nor the A2A card's agent/protocol version
  establishes the deployed SDK version. Keep ordinary updates separate from
  security advisories and end-of-support notices.

Suggested subject: `Gjallar SDK X.Y.Z available: <main change>`.
Suggested body: what changed; who is affected; available packages and commands;
rebuild/redeploy instructions; release notes; required action or optional status.
Adapt language to the operator's known preference. Keep announcements operational.

## Mandatory console notification

- Prefer the production CI announcement path `POST /api/v1/sdk/releases/announce`
  with the narrowly scoped `X-Release-Notification-Key`. It independently checks
  package registries, publishes the available console notice and snapshots its
  private email queue. A 202 queued result is separate from provider acceptance
  and delivery. Missing mailer configuration is 503 with the console retained;
  inspect aggregate `/sdk/releases/{id}/email-status` before retrying the same
  reviewed metadata. Notification retries must not republish packages.
- Use the API's admin publication path `POST /api/v1/sdk/releases`; prepare its
  structured metadata from the reviewed changelog. From the sibling API repo,
  `python -m scripts.publish_sdk_notification --file release.json` checks the
  package registries without writing. When console publication is in scope,
  add `--publish --api-url https://api.gjallarai.com` and use the configured
  `ADMIN_API_KEY` environment variable. Never put credentials in a command or
  release JSON. For local rehearsals use the default localhost API instead.
  Migration 00080 and the matching API/web build must be installed before this
  path is live; do not claim an un-deployed route already notified operators.
- The console detail link is `https://gjallarai.com/notifications?notice=<id>`.
  Fetch and verify the stored notice using operator authentication before
  recording console visibility as verified. Idempotent publication preserves
  read state; changed content under the same version/package key is a conflict.
  A newly available package set creates a distinct notice rather than changing
  an already-read notice invisibly.
- The operator console must expose a Notifications tab with a visible unread
  indicator. Persist release announcements and each account's read state across
  sessions/devices; an email receipt or another operator's action does not mark
  this account's notice read.
- Show SDK release version and publication date, actual Python/npm availability,
  affected old-version ranges, update type (improvement, bug fix, security fix,
  or breaking change), full change details, migration/upgrade steps, official
  release links, and a support deadline only when explicitly applicable.
- Show the operator's relevant agents and their deployment status. Where the
  running SDK version has not been observed, show Unknown and explain how to
  verify it. A current package version, read notice or successful CLI command
  never proves that an existing deployment upgraded.
- Keep release metadata shared, while read state and owned deployment details
  remain account-scoped. Do not expose another operator's agents or versions.
- Use the same canonical content and package-availability evidence for email
  and console. Include a console detail link in the email. An unread badge,
  dashboard banner or transient toast alone does not replace the detailed tab.
- If the console API/tab or publication path does not exist, retain this as an
  explicit outstanding implementation requirement. Updating this skill alone
  does not create a functioning console notification system.

## Delivery evidence and recovery

- The shared Resend ledger is the API's migration 00081 tables and service-only
  RPCs. Use it for CI and configured API delivery; do not create a second local
  ledger for the same production messages. It keys deduplication by environment,
  authoritative operator account, SDK version and package ecosystem, freezes the
  request before sending, and reconciles signed provider events. The current
  verified email is a recipient snapshot, not the stable account identity.
- Reuse the configured durable ledger. If none exists for an agent-run release,
  establish a private transactional ledger under
  `~/.gjallar/release-notifications/` (directory mode 0700, data files 0600),
  outside tracked repositories, with unique delivery keys and atomic claims.
  Creating this reversible local delivery record is part of the authorized
  notification task. CI workers need shared durable storage, not an ephemeral
  runner file. If a suitable ledger cannot be established, retain pending drafts
  and report the missing storage instead of sending without recovery evidence.
- Use a durable ledger keyed by production environment, authoritative account,
  package ecosystem, version, and email channel. A combined email resolves both
  package keys. Atomically claim work before sending so concurrent release jobs
  cannot send the same announcement twice. Keep address lists out of public logs.
  The current verified address is a snapshot, not the permanent deduplication
  identity. If an address is later reassigned to a different account, that new
  operator can receive its own availability notice at the same address. The
  guarantee is per account, not one lifetime message per mailbox. Replaying an
  existing notice never adds newly registered accounts to its old snapshot.
- Store recipient-selection time, package availability evidence, content
  revision, send attempt/time, provider message ID, and outcome. Use provider
  idempotency when available. Never print credentials or tokens.
- Distinguish planned, sending, provider-accepted, delivered, failed, and
  unknown outcomes. Provider acceptance proves submission, not inbox delivery;
  acknowledge this limit and consume delivery/bounce events where available.
- Retry confirmed transient failures at most three total attempts with backoff.
  After that, record a failure and the concrete recovery step. Do not loop forever.
- If the send times out after possible acceptance, reconcile with provider IDs
  or idempotency records before retrying. Without reconciliation, mark unknown
  and require investigation; blindly resending can duplicate the email.
- If no provider, recipient access, or durable ledger exists, preserve the draft
  and a private pending-recipient plan in an approved storage location. Report
  what is missing. Never fabricate a receipt or mark an unsent email complete.
- A later recovery run sends only unresolved notifications. A bounce is a
  remediation obligation, not successful delivery; retain the failed outcome.
- For the sending obligation, provider acceptance with a recorded receipt is
  sufficient when no delivery events are available: report "submitted; delivery
  unverified", not "delivered". An accepted send awaiting delivery telemetry is
  not a reason to resend. Where delivery/bounce events exist, reconcile them and
  keep any known failed delivery open for remediation. A missing receipt or
  timeout remains unresolved rather than being counted as submitted.

## Deployment updates

- Owner-managed fleet: pin the target SDK, build distinct versioned container
  images, record their digests, retain the previous images, and test the actual
  built artifacts with signed A2A calls, self-evaluation, and representative work.
- Deploy one low-impact agent first; verify actual behavior before proceeding
  sequentially. Recheck platform request-draining behavior before promising
  uninterrupted long tasks. On failure, stop and restore the prior artifact.
- AWS App Runner needs a newly built/published image and a verified deployment
  operation; changing the requirements file or SDK registry alone changes no
  running container. Inspect the existing explicit image-repull path and wait
  for operation completion rather than assuming `update_service` pulled it.
- External operators: offer dependency-update PRs and reusable CI workflows.
  Automatic deployment requires their authorized policy and deployment system;
  registration or email receipt supplies no server access or upgrade permission.
- Require communication compatibility rather than a universally latest SDK.
  A newer release alone is not evidence an old deployment is broken or unsafe.

## Completion evidence

Report the exact public package versions; the console announcement/detail URL,
verified operator visibility and read-state isolation; notified operator counts with explicit
exclusions; provider-accepted versus delivered counts where known; unresolved
send/bounce outcomes; contract verification; and any separately authorized
deployments/rollback. Update project progress and handoff records without
overwriting unrelated work. Skill creation itself is validated as documentation;
it must not be reported as a live email automation or a completed SDK release.
