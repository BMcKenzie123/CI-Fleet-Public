# 0027 — Runner label scheme for consumer workflows

- **Status:** accepted
- **Date:** 2026-04-30

## Context

Phases 1-8 stood up the substrate. The runners advertise the label
sets fixed in ADR-0006 and ADR-0013:

- `ci-light`: `self-hosted, linux, app1, light`
- `ci-heavy`: `self-hosted, linux, app1, heavy, docker`

Phase 9 starts migrating consumer repos (`tradeup.tf`,
`checkpaint.tf`, `bedrock.tf`, eventually `autobot-fork-of-fork`)
off `runs-on: ubuntu-latest` and onto the fleet. Before per-workflow
PRs go out, the consumer-facing label contract needs to be locked
in writing — otherwise every migrating workflow re-litigates the
same questions ("do I need `app1`?", "should I include `docker`?",
"why no `linux`?") in PR review.

The questions are:

1. **Which labels are required in `runs-on`?** The runner advertises
   five labels for `ci-heavy`; not all of them are useful as a
   consumer-side filter.
2. **What does each label mean to a workflow author?** `light` and
   `heavy` are obvious; `app1` and `linux` need a documented role.
3. **What is reserved for future use?** When a second host appears,
   we don't want every existing workflow to need editing.

The runners themselves are not changing — this ADR is about which
of the advertised labels consumer workflows are expected to put in
their `runs-on`, and how to think about each one.

## Decision

Consumer workflows pin runners with one of these two `runs-on` shapes:

```yaml
runs-on: [self-hosted, linux, light]   # most jobs
runs-on: [self-hosted, linux, heavy]   # Docker, integration, big compile
```

Three labels each, in this order. The reasoning per label:

- **`self-hosted`** — required. Excludes GitHub-hosted runners.
  Without it, a typo in any other label silently routes the job to
  `ubuntu-latest` and quietly bills minutes. Always first.
- **`linux`** — required. The runners are Linux today and will be
  Linux for the foreseeable future, but jobs that need macOS or
  Windows must opt out via a different `runs-on` entirely (see
  ADR-0029 fallback path). Including `linux` here makes the OS
  expectation explicit and survives future GPU / ARM additions
  without re-routing accidentally.
- **`light`** or **`heavy`** — required. Picks the runner class.
  See "Light vs heavy classification" in the migration guide for
  the criteria. Exactly one; never both.

Two labels are advertised by runners but **deliberately excluded**
from the consumer contract:

- **`app1`** — runner-side only. Reserved for future multi-host
  expansion (`app2`, `app3`). When a second host appears, we will
  add a host-aware routing label without rewriting every existing
  consumer workflow. Today there is only one host, so `app1` would
  be redundant in `runs-on`. ADR-0013 already pins the runner-side
  label; this ADR clarifies that consumers don't include it.
- **`docker`** — runner-side only on `ci-heavy`. The label was
  introduced when we anticipated workflows that explicitly opted
  into Docker capability. In practice, all of our Docker-needing
  workflows are also resource-heavy, so `heavy` already implies
  Docker. Asking consumers to write `[self-hosted, linux, heavy,
  docker]` is redundant and creates a footgun (a workflow with
  `[self-hosted, linux, light, docker]` would never get scheduled
  because no light runner advertises `docker`). The label remains
  on `ci-heavy` for future selectivity but is not part of the
  documented consumer contract.

Two labels we explicitly do not introduce:

- No OS-version label (`ubuntu-22.04` etc.). The runners track
  Ubuntu LTS via the LXC image; workflow authors should treat the
  fleet as "current Ubuntu LTS" and pin tooling versions in the
  workflow if a specific version matters.
- No tenant label (`ci`, `bots`). The bots tenant has its own
  separate fleet declaration (ADR-0021); the CI tenant's label
  contract does not need to mention it. Cross-tenant pollution is
  prevented by runner group permissions, not by labels.

## Consequences

### Positive

- **One contract for every migrating workflow.** Repo owners copy
  one of two `runs-on` blocks; PR review converges.
- **Future host expansion is one ADR away.** Adding `app2` requires
  a new ADR to document host-aware routing, but the existing
  workflows don't need editing. The `app1` reservation is the cheap
  insurance.
- **No surprise routing.** With `self-hosted, linux, <class>`,
  every label in the set is meaningful; there's no extraneous label
  whose typo would silently mismatch.

### Negative

- **`docker` becomes documentation-only.** Anyone reading the
  runner's advertised labels via `gh api .../runners` sees
  `docker` listed and might assume they should include it. Mitigated
  by the migration guide explicitly calling this out.
- **Consumers gain a vocabulary they need to learn.** Three labels
  is more than `ubuntu-latest`. Mitigated by the guide's quickstart
  and by the labels being short and stable.

### Neutral

- The runner-side label set (ADR-0006 / ADR-0013) is unchanged.
  This ADR only shapes what the consumer side writes.

## Alternatives considered

### Option A — Include `app1` in the consumer contract

`runs-on: [self-hosted, linux, app1, light]`. Matches what the
runner advertises one-for-one. Rejected because every existing
workflow would need to be edited the day we deploy `app2`, even
though "I want a light runner on whichever host has capacity" is a
perfectly normal request. Reserving the host label for the day it
actually distinguishes something is the cheaper move.

### Option B — Drop `linux` too

`runs-on: [self-hosted, light]`. Three labels feels like overkill
when only `light` carries information today. Rejected because the
day someone adds a Windows or macOS runner (unlikely but possible
for niche workflows), every existing self-hosted workflow would
silently become eligible for it. Including `linux` is a cheap
explicit-is-better-than-implicit guard.

### Option C — Single combined label per class

Advertise `ci-light` and `ci-heavy` as the only labels and drop
the others. Compact but loses the `self-hosted` filter that
prevents silent fallthrough to GitHub-hosted, and conflates two
things (capability tier + scheduler hint) into one string.
Rejected.

### Option D — Make `docker` a real consumer label

Tighten `ci-heavy` so `[self-hosted, linux, docker]` actually
schedules. Possible, but the only jobs that want Docker are also
the heavy jobs; the orthogonal capability doesn't earn its
complexity. Rejected; document `docker` as runner-side only.

## References

- ADR-0006 — Two runner classes: light and heavy.
- ADR-0013 — Runner naming and class conventions.
- ADR-0021 — Multi-tenant substrate (the bots tenant lives outside
  this label scheme).
- `docs/operations/CI_MIGRATION_GUIDE.md` — the consumer-facing
  documentation.
