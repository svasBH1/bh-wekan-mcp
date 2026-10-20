# CLAUDE.md — Wekan MCP Server

## Project Info

- **Version:** 0.3.6
- **Target Wekan:** v7.60.0 (developed and tested against this version; other Wekan versions may have API differences)
- **Status:** Active development

## Semantic Versioning

When making code changes (fixes, features, etc.):
1. Bump `__version__` in `server.py` (line 5)
2. Update ALL markdown docs: `grep -r "Version:.*x.y.z" --include="*.md"` 
3. **Required version updates:**
   - `server.py` — `__version__` variable
   - `CLAUDE.md` — Project Info header
4. **Optional (if you maintain these locally):**
   - `PLAN.md` — Project header
   - `DEVLOG.md` — Version line

## The Mission

Maintain and extend the Wekan MCP server that enables AI agents to interface with Wekan project boards via Model Context Protocol.

---

## Architecture & Infrastructure

- **Integration Layer:** MCP Python SDK (FastMCP) + `requests` (raw REST, no `python-wekan`).
- **Wekan Instance:** Configured via `WEKAN_URL` in `.env` (defaults to `https://wekan.example.com`)
- **Auth:** Bearer token via service account from `.env` (WEKAN_API_TOKEN, WEKAN_USER_ID).
- **Deployment:** Install to `/opt/wekan-mcp` (created by `install.sh`). Run by MCP client directly via stdio.
- **No systemd required** — MCP servers using stdio run on-demand when the client connects.

### Wekan Source Code Reference (Optional)

This MCP server was developed and tested against **Wekan v7.60.0**. The API quirks documented below were discovered against this specific version; other Wekan versions may behave differently.

To inspect the Wekan v7.60.0 source for local development:
```bash
git clone --branch v7.60.0 https://github.com/wekan/wekan.git wekan-src
```

Useful files for understanding API contracts:
- `wekan-src/models/checklistItems.js` — Checklist item endpoints
- `wekan-src/public/api/wekan.yml` — API specification
- Use these to verify expected request/response formats when debugging API issues.

`wekan-src/` is gitignored — clone it locally only if you need it for development.

---

## Operational Mandates

### Security

- **Never commit `.env`** — it contains your Wekan API token. The `.gitignore` excludes it by default.
- **Use a dedicated service account** — create a separate Wekan user for the MCP server with only the permissions it needs.
- **Use HTTPS** — never point `WEKAN_URL` at an HTTP endpoint; the login endpoint sends credentials in plaintext.
- **Rotate tokens if exposed** — re-issue via `POST /users/login` in Wekan, then update `.env`.
- **Restrict `.env` permissions** — `chmod 600 .env` so only the owner can read it.

---

## Wekan v7.60 API Quirks Discovered

### Correct Endpoints
- `get_card`: Use `/api/boards/{board_id}/lists/{list_id}/cards/{card_id}`, NOT `/api/cards/{card_id}`
- `get_comments`: Separate endpoint `/api/boards/{board_id}/cards/{card_id}/comments`
- `get_checklists`: Separate endpoint `/api/boards/{board_id}/cards/{card_id}/checklists`

### Request Body Fields
- Checklist items: Use `{"title": text}`, NOT `{"text": text}` (verified in Wekan source `checklistItems.js` line 314)
- Comments: Use `{"comment": text}`, NOT `{"text": text}`

### Card Color and Labels (v0.1.2)
- Card color: PUT `/api/boards/{board_id}/lists/{list_id}/cards/{card_id}` with `{"color": colorName}`.
- `get_card` returns `color` and `labelIds` (v0.1.2+).
- Board labels: `[{_id, name, color}]` stored on board. Read via GET `/api/boards/{board_id}`.
- Add board label: PUT `/api/boards/{board_id}/labels` with `{"label": {"name": name, "color": color}}`.
- Edit board label: read + modify + push whole `labels` array (no dedicated endpoint).
- Card `labelIds`: read + append/remove + push (no dedicated endpoint).

### Checklist and Comment Reading (v0.1.4)
- `get_checklists`: Bulk endpoint `/checklists` returns checklists without items. Must fetch each individually via `/checklists/{checklistId}` to get items.
- `get_checklist_item`: Fetches single item from checklist's items array (v7.60 doesn't have `/items/:itemId` list endpoint).
- `get_comments`: API returns field as `comment`, not `text`. Same for `get_comment`.

### HTTP Response Handling
- Some endpoints return empty body (204 or empty JSON) — helpers handle this gracefully.

---

## Known Issues (Wekan v7.60)

| Issue | Status | Root Cause |
|-------|--------|-----------|
| Activity user display bug | **Wekan bug** | Frontend shows current viewer instead of activity userId (ReactiveCache lookup returns current session user) |
| Email notifications show "undefined" | **Wekan bug** | userId not resolved in activity creation - likely userId not set in activity document |
| Editing checklist titles not supported | **Wekan API limitation** | No PUT endpoint for checklist titles; must delete and recreate manually |
| WIP limits are read-only | **Wekan API limitation** | No endpoint to set WIP limits; MCP only reads them |

### Activity Display Bug Details

When MCP server actions are performed (move_card, add_checklist, add_checklist_item, etc.):
1. The activity is correctly created in Wekan with the proper `userId`
2. However, Wekan's frontend displays the name of whoever is currently viewing the board
3. This is a Wekan v7.60 bug in `ReactiveCache.getUser()` used by `activity.user()` helper
4. The bug manifests as:
   - Any user viewing the board sees their own name attached to all activity entries, regardless of which service account or user actually performed the action
5. Email notifications show "undefined" because the user lookup failed entirely

Workaround: This is a Wekan upstream bug. The MCP server works correctly - the data is stored with the correct userId. Only the frontend display is affected.

---

## When Modifying server.py

1. **Bump version on ANY code change** — See "Semantic Versioning" section above for rules.
2. Update version in: `server.py`, `CLAUDE.md` (and `PLAN.md`/`DEVLOG.md` if you maintain them locally)
3. **Always use the HTTP helpers** (`_http_get`, `_http_post`, etc.) — never bare `requests`.
4. **Always validate inputs** with `_validate_id()` or `_validate_nonempty()` before HTTP calls.
5. **Always catch `HTTPError` and `ConnectionError`** explicitly, then `Exception` as fallback.
6. **Return consistent types** — tools return `dict` with `{"error": ...}` on failure, or typed data on success.
7. **Add `@mcp.tool()` decorator** — single decorator only.
8. **Log warnings** for silent fallbacks (e.g., auto-selected swimlane).
9. **Verify API formats** against `wekan-src/` source when debugging endpoint issues.