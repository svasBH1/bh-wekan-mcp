# AGENTS.md

Python MCP server (FastMCP, stdio) that wraps the Wekan REST API with plain `requests`.
Built and tested against Wekan v7.60.0; other Wekan versions may differ.

## Changing server.py

- Bump `__version__` in `server.py` on every code change (semver)
- Make HTTP calls only through `_http_get`, `_http_post`, `_http_put` and `_http_delete`;
  they add the auth header, apply the concurrency limit and handle empty responses
- Validate inputs with `_validate_id()`, `_validate_nonempty()` or `_validate_color()`
  before any HTTP call
- Catch `HTTPError` and `ConnectionError` explicitly, then `Exception`; a failed tool
  returns a `dict` with an `"error"` key
- One `@mcp.tool()` decorator per tool
- Log a warning on any silent fallback, such as picking the default swimlane

## Tests

`WEKAN_API_TOKEN=dummy python -m unittest discover tests` runs the mocked tests.
Live tests need a real token and a scratch board; see `.env.example`.

## Wekan v7.60 API quirks

- One card: `/api/boards/{board}/lists/{list}/cards/{card}`, not `/api/cards/{card}`
- Comments and checklists have their own endpoints under `/api/boards/{board}/cards/{card}/`
- Checklist items take `{"title": ...}`, not `{"text": ...}`
- Comments take and return `comment`, not `text`
- `GET .../checklists` returns checklists without items; fetch each checklist for its items
- Card color: PUT the card with `{"color": ...}`
- Add a board label: PUT `/api/boards/{board}/labels` with `{"label": {"name": ..., "color": ...}}`
- Edit a board label or a card's labels: read the whole `labels` or `labelIds` array,
  change it, PUT it back (no per-label endpoint)
- Some endpoints return 204 or an empty body; `_http_get`, `_http_post` and `_http_put`
  return `None` for those

To check an API contract, clone the matching Wekan source into the gitignored `wekan-src/`:
`git clone --branch v7.60.0 https://github.com/wekan/wekan.git wekan-src`. The useful
files are `public/api/wekan.yml` and `models/*.js`.
