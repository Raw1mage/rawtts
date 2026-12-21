# Handoff: RawTTS Live Meeting ASR & Code-Driven Slides (`meeting/live-slides`)

## Execution Contract

- **Deliverable**: Implement the `會議實錄` (Live Meeting ASR + `cmsgw ext` `a2c` Agent + Sandboxed Code-Driven Slides) feature across `backend/app/meeting/**`, `backend/app/storage/meeting_repo.py`, `frontend/src/**`, and `deploy/{nginx.conf,docker-compose.yml}` strictly conforming to `idef0.json` (1:1 leaf-to-path, facade `<= 500` LOC, leaf `<= 800` LOC, single-owner mutable state, acyclic DAG), `grafcet.json`, `data-schema.json`, `errors.md`, and `test-vectors.json`.
- **Execution Order**: Complete **Milestone 1 (Thin Slice)** end-to-end first (using deterministic `mock` ASR and `mock`/`cmsgw` client with full WebAudio, WebSocket, SQLite, sanitizer, SSE, sandboxed `iframe`, and offline HTML export) and verify green `pytest` + `npm run build` BEFORE entering Milestone 2 (live cloud streaming ASR) or Milestone 3 (live `cmsgw ext` provisioning & `dockerlab` deploy).
- **Definition of Done**: All Milestone 1–4 tasks ticked with machine-verifiable `artifact:` paths, `python3 scripts/verify_release.py` green (`ok: true`), `plan-validate.ts --placeholders block` clean (0 module/contract blockers), real-phone CDP QA passing, and `VANS-GATE-2` passed via `spec_verify_milestone`.

## Required Reads

- `AGENTS.md` (RawTTS storage abstraction, GPU separation, security, and deployment invariants)
- `plans/meeting_live-slides/idef0.json` & `plans/meeting_live-slides/idef0.A0.svg`..`A4.svg` (SSOT code map and module ceilings)
- `plans/meeting_live-slides/grafcet.json` & `plans/meeting_live-slides/grafcet.svg` (runtime concurrency and turn-serialization controller)
- `plans/meeting_live-slides/design.md`, `spec.md`, `data-schema.json`, `errors.md`, `test-vectors.json`
- `$HOME/.local/share/opencode/skills/coding-discipline/SKILL.md`
- `$HOME/.local/share/opencode/skills/cmsgw-ext-channel/SKILL.md`
- `$HOME/.local/share/opencode/skills/vertex-oauth-audio/SKILL.md`
- `$HOME/.local/share/opencode/skills/frontend-design/SKILL.md`

## Stop Gates In Force

1. **Human Plan Approval Gate (`designed -> planned -> implementing`)**: Do NOT begin product code implementation until the operator reviews and approves this `designed` specification package.
2. **Milestone 2 Cloud ASR Selection Gate**: Before wiring live credentials in Milestone 2, confirm with the operator which cloud streaming ASR provider (`vertex-stt-v2`, `gemini-live`, or `openai-realtime`) goes live first and where its isolated container secret lives.
3. **Milestone 3 `cmsgw ext` & `dockerlab` Provisioning Gate**: Never run `cmsai ext upsert`, generate production keys inside git, or deploy/restart `dockerlab` containers without explicit operator authorization.
4. **Security Sandbox Invariant (Hard Red Line)**: Never add `allow-same-origin` to the slide `iframe` `sandbox` attribute, never disable backend HTML/SVG sanitization, never silently fall back across ASR providers, and never log/commit private keys, OAuth tokens, or API keys.
5. **User-Only Plan Graduation Gate**: Never call `plan_graduate`; report readiness once `verified`.

## Execution-Ready Checklist

- [ ] Operator approves `plans/meeting_live-slides/` architecture (`DD-1`..`DD-9`), IDEF0 module layout, and Milestone 1 Thin-Slice scope.
- [ ] Operator confirms primary cloud streaming ASR provider (`vertex-stt-v2`, `gemini-live`, or `openai-realtime`) and container secret strategy before Milestone 2.
- [ ] Operator confirms `cmsgw ext` client ID (`rawtts-meeting-slides`), egress CIDR (`dockerlab` IP vs proxy peer IP), `e2ee_mode` (`required` vs `optional`), and `x-opencode-directory` binding before Milestone 3.
- [ ] Operator confirms outer reverse proxy (`cms.thesmart.cc`) WebSocket `Upgrade` forwarding on `/rawtts/api/meetings/*/stream` before live deployment.
