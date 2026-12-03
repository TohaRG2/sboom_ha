# SBoom 0.40.0 Stable Release Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to execute this release inline. Steps use checkbox syntax for tracking.

**Goal:** Publish SBoom0.40.0 as a full stable release, merge PR5 and install it on the user’s Home Assistant instance.

**Architecture:** Promote existing tested beta functionality without changing its runtime behavior. Preserve local PIN authentication, optional TV controls and the public transport lease used by SberHome6.5.1.

**Tech Stack:** Python3.11+,pytest,Node22,Ruff,HA2024.12+,GitHub/HACS.

**Spec:** User instruction «давай полноценный релиз sboom»; existing README and docs/sber-tv-beta-testing.md define TV limitations.

## Global Constraints

- Keep main IDEA checkout and its unrelated dirty files untouched; reuse isolated beta worktree.
- Version source is custom_components/sboom_ha/manifest.json plus CHANGELOG.md; never add a project version to pyproject.toml.
- Preserve main CI fixes: no separate Pillow runtime requirement, config-entry-only setup and valid HACS categories.
- TV functionality remains experimental, opt-in and disabled by default; no new claim of hardware acceptance.
- Preserve entity IDs, PIN and compatibility with SberHome6.5.1.
- Back up code outside custom_components; no HA storage edits, Core upgrade or forced Git push.
- User explicitly authorized autonomous release and installation; no repeated approval gate.

## Review Focus

- Main/beta merge must not reintroduce the removed Pillow requirement or discard TV feature guards.
- Stable0.40.0 must be a non-prerelease/latest release with a matching manifest and correct component-root ZIP.
- Existing SBoom/SberHome local connection coordination must survive stable installation.
- No unrelated dirty files or private research artifacts enter the release archive.
- Check exact final commit CI before merge/tag and compare published archive to installed files.

### Task 1: Promote, verify and publish

**Files:** manifest.json,CHANGELOG.md,README.md; merge existing main fixes; this plan.

**Interfaces:** Existing coordinator.async_transport_lease and service/entity IDs stay unchanged.

- [ ] Run baseline `pytest tests/ -q`, Node UI tests and Ruff; record actual results.
- [ ] `git merge --no-commit origin/main`; resolve each conflict preserving both intents, version0.40.0 and complete changelog history.
- [ ] Add stable release notes, update README minimum compatible SBoom version and retain TV experimental wording.
- [ ] Run full pytest, `node --test tests/ui/*.test.mjs`, Ruff and compile checks; independent review of merge/promotion diff.
- [ ] Commit version+changelog+merge together; push PR5, update its description, mark ready, verify exact-head CI.
- [ ] Build component-root ZIP and SHA256 manifest; back up/install/check/restart HA, verify files and both entries.
- [ ] Merge PR5 normally, verify merged tree equals installed source, tagv0.40.0 and publish stable/latest release with sboom_ha.zip and Russian notes.
- [ ] Download published ZIP, compare hashes, verify latest release and main CI; update project memory and acceptance record.
