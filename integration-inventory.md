# FormBharat integration inventory (final execution)

## Repository baseline
- Branch: `main` @ `b88b7ea` tracking `origin/main`
- Remote: `https://github.com/formbharatofficial/Formbharat.git`
- Working tree: large uncommitted Universal Agent / vault / test surface (preserved)

## Prior parallel agents
Previous launch subagents were aborted before full integration. This mission recovered by inspecting the working tree (source of truth) rather than re-running all 18 agents blindly.

Independent streams used in this mission:
- Explore: prior-agent recovery, AI live-path audit, security/payment audit, dead-code audit
- Implement: security/payment doc honesty; vault/consent verification

## Workstream status

| Stream | In tree already | Fixed this mission | Remaining |
| --- | --- | --- | --- |
| A AI/Gemini | agent_brain/loop/planner, formbharat_agent, model_provider | Wire AI field_semantics → plan_page; non-sensitive model hints; live proposer in universal workflow; Gemini live smoke OK | Durable site_knowledge disk persistence optional |
| B Browser | apply_ai_guide, WorkflowSession, readback, attach | Agent/workflow sync; proposer fallback on live path | Live SSC/RRB/Sarathi certification |
| C Vault | encryption, consent, ownership tests | utcnow deprecation cleanup | — |
| D Portals | practice E2E + Sarathi offline | Honesty docs | Live portals NOT TESTED |
| E Core app | registration/profile/tracker/eligibility | Regression batches | — |
| F Payment/OTR | ₹20 fee + Razorpay test + board OTR storage | Owner fee confirmed ₹20; live keys refused | Live Razorpay + official OTR create unsupported |
| G Security | request_guard, ownership, safety | Batches green | Continuous review |
| H Tests | large suite | Batched runs (hang risk if unbounded) | Full-suite unbounded still risky |
| I Cleanup | — | Conservative: no broad deletes; poc/ KEEP | Only proven-dead later |
| J Production | PRODUCTION_LAUNCH.md | Fee/portal/blocker sections | Owner deploy auth |

## Deleted files
None in this mission (evidence threshold not met for broad dead-code removal).
