# Stereo Pair Protection Beta Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans. User explicitly authorized autonomous design, implementation, publication and invitation to the reporter.

**Goal:** Publish a SBoom beta that identifies existing native stereo pairs and rejects a separate playback start while the partner is playing, including concurrent starts.

**Architecture:** A shared stereo resolver and asynchronous start guard serve all native SBoom playback paths. Existing diagnostic entities and the panel expose this topology. A virtual pair controller delegates to one member through the same guard, without pretending to create native stereo groups or know a native leader.

**Tech Stack:** Python 3.11+, Home Assistant 2024.12+, existing asyncio/dataclasses/websocket interfaces, Lit UI, pytest and Node tests.
**Spec:** Approved user request and .codex/research/2026-12-09-stereopair-topology-analysis.md.

## Global Constraints
- Local PIN transport only, one existing coordinator/WS per physical speaker, no new dependencies.
- Keep main IDEA checkout unchanged; use current isolated beta worktree.
- Native fields may be missing, malformed, asymmetric or stale. Never infer pairing from names, rooms, equal track or left=leader.
- Do not advertise GROUPING/join/unjoin or hardware acceptance without evidence.
- All source commits bump manifest and CHANGELOG. Final beta version uses existing vX.Y.Z-beta.N tag convention.
- User authorization includes prerelease publication and a public issue #7 test invitation. No merge to main or upstream PR unless necessary/requested.

## Review Focus
- Simultaneous starts cannot both reach two native clients.
- Partial/empty state does not accidentally erase a configured pair; explicit removal clears it.
- Unknown/offline/unloaded partner cannot silently bypass a previously known pair.
- All playback paths, including queue/history and service fanout, enforce the same guard.
- Diagnostics must not expose PIN tokens, raw JSON, URLs or unrelated personal state.

## Task 1: Resolve topology and serialize playback starts
**Files:** create custom_components/sboom_ha/stereo.py and tests/test_stereo.py.
**Interfaces:** stereo_attributes(coord)->dict; resolve_stereo(coord)->StereoPairInfo; async_stereo_playback(coord) async context manager; StereoPlaybackError(HomeAssistantError).
- [x] Write failing tests for reciprocal IDs, independent speakers, malformed/self/ambiguous peer IDs, left/right, unresolved/conflicting/offline peer, busy/buffering peer, simultaneous starts, cancellation/failure and reservation expiry.
- [x] Implement resolver using config entries runtime_data and native identity, never names.
- [x] Protect starts under shared per-pair locks and short post-success reservation; a failed/cancelled call releases the reservation.
- [x] Expose stable read-only attributes with status, raw partner/channel, resolved partner/member entity IDs, block reason; no GROUPING flag.
- [x] Run focused tests and review task.

## Task 2: Integrate guard and preserve trustworthy state
**Files:** coordinator.py, _parsers.py, _models.py only if needed, websocket_api.py, services.py; relevant existing/new tests.
**Interfaces:** coordinator.async_play_deeplink(url) is the single guarded content-start method; async_execute('play') uses the same guard.
- [x] Add failing tests that reach actual WS play, queue, services, media_player resume and concurrent different targets.
- [x] Route every play_deeplink call through coordinator.async_play_deeplink, retaining error type and visible explanation.
- [x] Guard play/resume only, leave pause/stop/volume/next controls operational; avoid duplicate same-target service dispatch.
- [x] Preserve absent device subsystems in partial state while respecting explicit false/empty stereo updates; validate stereo scalar types.
- [x] Include topology in WS device/state and diagnostics using allowlisted fields.
- [x] Verify focused and full tests.

## Task 3: HA entities and panel
**Files:** media_player.py, sensor.py, diagnostics.py, www UI, UI tests; new virtual pair module if needed.
**Interfaces:** consume stereo_attributes and resolver; no guessed native leader.
- [x] Add read-only stereo attributes to existing media_player and multiroom sensor.
- [x] Surface pair/channel/partner and a clear disabled-start explanation in panel; server guard remains authoritative.
- [x] Add stable optional virtual pair media_player for confirmed reciprocal members, delegating controls to a single member and using existing guarded start paths. Do not remove physical entities or existing IDs.
- [x] Add focused entity/UI tests including discovery/removal, rename and offline members.
- [x] Ensure redacted diagnostics provide enough evidence for reporter acceptance.

## Task 4: Review, beta publication and reporter handoff
**Files:** manifest.json, CHANGELOG.md, README/docs testing instructions; release artifact.
- [ ] Run full Python and UI suites, Ruff, py_compile, JSON/diff checks, independent review.
- [ ] Commit beta version and tracked changes. Push feature branch, create beta tag and GitHub prerelease with integration-only zip.
- [ ] Wait for GitHub CI, repair failures before handoff.
- [ ] Post issue #7 comment linking beta and concise steps: enable prereleases, create pair in Salut, verify topology, start first, verify second blocked, pause and retry, concurrent automation, download sanitized diagnostics.
- [ ] Verify release asset/tag and comment URL; update memory and report actual limits.


## Execution record

- Baseline 689 Python tests passed. Final local verification 818 Python tests, 16 UI tests, Ruff, py_compile and diff checks passed.
- Independent backend and presentation reviews completed; three concurrency/unknown-state bypasses and parser invalid-input gap fixed with RED/GREEN regression tests.
- Ruling: both-playing blocks new starts until pause; no native leader is inferred from L/R.
- Ruling: retain observed topology across unload/reload; explicit config entry removal or changed native identity clears its cache.
- Ruling: virtual pair controller is optional and disabled by default until hardware acceptance; no GROUPING flag.
- Hardware acceptance remains open and is delegated to the issue reporter with two compatible speakers.
