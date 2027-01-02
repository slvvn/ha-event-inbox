# AGENTS.md — Event Monitor

## Spec and product must stay in sync

`RATIONALE_AND_REQUIREMENTS.md` is the authoritative product specification for Event Monitor. It describes the intended product as requirements, not as a changelog or as-built history.

Mandatory rule for every change:

1. **Update the spec with the code — in the same change and same commit.** Any change to behavior, API endpoints/parameters/responses, MCP tools, configuration/options, storage schema/migrations, parsing/extraction rules, search/filter semantics, UI flows, or invariants requires a corresponding update to `RATIONALE_AND_REQUIREMENTS.md`.
2. **Do not land drift.** If implementation and spec disagree, do not silently follow the code or the spec: resolve the disagreement by updating the implementation to match the intended requirement, or update the spec when the requirement itself is intentionally changing. Never commit a change that leaves the spec describing different behavior.
3. **Write the spec forward-looking.** Requirements use normative language ("shall") and describe what the product must do. Do not write changelog entries, version history, "was removed", "currently", or references to this repo already having been built into the requirement text.
4. **Update docs and tests together.** Keep `README.md` user-facing claims consistent with the spec and implementation, and update/add tests under `event-inbox/tests/` for changed invariants or behavior.
5. **Verify before finishing.** Run `python -m unittest discover -s event-inbox/tests -v` and `npm run build` in `event-inbox/frontend/` for affected changes (plus `py_compile` for Python edits).

## Project orientation

- `event-inbox/` — Home Assistant app: FastAPI backend (`app/`), SolidJS/Vite frontend (`frontend/`), add-on config, Dockerfile, run script.
- `event-inbox/tests/` — stdlib unittest suite; tests use isolated temporary data directories and must never touch real `/data`.
- `RATIONALE_AND_REQUIREMENTS.md` — product requirements/spec (source of truth for intended behavior).
- `README.md` — user-facing installation/usage documentation.
- Storage: SQLite at `/data/events.db` (WAL); listeners: UI+API `8098` (ingress only), webhook intake `8099`, MCP `8100`.
- Never print or commit secrets: webhook tokens, MCP tokens, or generated webhook URLs containing tokens.
