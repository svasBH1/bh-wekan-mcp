"""
Wekan MCP Server
Model Context Protocol server for Wekan
"""
__version__ = "0.3.8"

import os
import sys
import logging
import time
import re
import threading
from typing import Optional
from urllib.parse import urljoin

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

load_dotenv()

WEKAN_URL = os.getenv("WEKAN_URL", "https://wekan.example.com")
API_TOKEN = os.getenv("WEKAN_API_TOKEN", "")
USER_ID = os.getenv("WEKAN_USER_ID", "")
WEKAN_VERSION = os.getenv("WEKAN_VERSION", "7.60.0")

ALLOWED_COLORS = [
    "white", "green", "yellow", "orange", "red", "purple", "blue", "sky",
    "lime", "pink", "black", "silver", "peachpuff", "crimson", "plum",
    "darkgreen", "slateblue", "magenta", "gold", "navy", "gray",
    "saddlebrown", "paleturquoise", "mistyrose", "indigo",
]

# Validate required configuration before server starts
if not WEKAN_URL:
    print("FATAL: WEKAN_URL is not set in .env", file=sys.stderr)
    sys.exit(1)
if not API_TOKEN or API_TOKEN in ("your_token_here", ""):
    print("FATAL: WEKAN_API_TOKEN is not set or still has placeholder value in .env", file=sys.stderr)
    sys.exit(1)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("wekan-mcp")

mcp = FastMCP("wekan-mcp")

# Limit concurrent HTTP requests to 3. Beyond N parallel tool calls, the
# additional calls wait here instead of overwhelming the Wekan API or
# corrupting the MCP stdio transport with interleaved responses.
_http_semaphore = threading.Semaphore(3)


@mcp.tool()
def get_mcp_version() -> dict:
    """Get MCP server version for debugging."""
    return {"version": __version__}


@mcp.tool()
def get_wekan_version() -> dict:
    """Get Wekan version from the Wekan instance /information page."""
    session = _build_session()
    try:
        resp = session.get(
            f"{WEKAN_URL}/information",
            headers=_get_headers(),
            timeout=60,
            allow_redirects=True,
        )
        html = resp.text
        match = re.search(r'WeKan\s+®\s+Version.*?<td>(\d+\.\d+\.\d+)</td>', html, re.DOTALL)
        if match:
            return {"version": match.group(1)}
    except Exception:
        pass
    return {"version": WEKAN_VERSION}


# ---------------------------------------------------------------------------
# HTTP session with retry/backoff (Issue #7, #3)
# ---------------------------------------------------------------------------

def _build_session() -> requests.Session:
    """Create a requests.Session with connection pooling and retry logic.
    
    Retries are limited to GET only — mutating operations (POST/PUT/DELETE)
    must not be retried on timeout to avoid creating duplicate resources
    (checklist items, cards, etc.). Timeout is generous (60s) because some
    Wekan cards with many checklists are slow to respond.
    """
    session = requests.Session()
    retry = Retry(
        total=3,
        backoff_factor=0.5,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def _get_headers() -> dict:
    return {"Authorization": f"Bearer {API_TOKEN}", "Accept": "application/json"}


# ---------------------------------------------------------------------------
# Shared HTTP helpers (Issue #2, #7)
# ---------------------------------------------------------------------------

def _headers(extra_headers: Optional[dict] = None) -> dict:
    headers = _get_headers()
    if extra_headers:
        headers.update(extra_headers)
    return headers


def _http_get(session: requests.Session, url: str, extra_headers: Optional[dict] = None, **kwargs) -> Optional[dict]:
    """GET with raise_for_status. Returns parsed JSON, None on empty response."""
    with _http_semaphore:
        resp = session.get(url, headers=_headers(extra_headers), timeout=60, **kwargs)
    resp.raise_for_status()
    if resp.status_code == 204 or not resp.text:
        return None
    return resp.json()


def _http_post(session: requests.Session, url: str, extra_headers: Optional[dict] = None, **kwargs) -> Optional[dict]:
    """POST with raise_for_status. Returns parsed JSON, None on empty response."""
    with _http_semaphore:
        resp = session.post(url, headers=_headers(extra_headers), timeout=60, **kwargs)
    resp.raise_for_status()
    if resp.status_code == 204 or not resp.text:
        return None
    return resp.json()


def _http_put(session: requests.Session, url: str, extra_headers: Optional[dict] = None, **kwargs) -> Optional[dict]:
    """PUT with raise_for_status. Returns parsed JSON, None on empty response."""
    with _http_semaphore:
        resp = session.put(url, headers=_headers(extra_headers), timeout=60, **kwargs)
    resp.raise_for_status()
    if resp.status_code == 204 or not resp.text:
        return None
    return resp.json()


def _http_delete(session: requests.Session, url: str, extra_headers: Optional[dict] = None, **kwargs) -> bool:
    """DELETE with raise_for_status. Returns True on 2xx; raises HTTPError otherwise."""
    with _http_semaphore:
        resp = session.delete(url, headers=_headers(extra_headers), timeout=60, **kwargs)
    resp.raise_for_status()
    return True


def _http_error(e: requests.exceptions.HTTPError) -> str:
    """'HTTP <status>', plus the reason when Wekan sends one as {"error": ...} or {"message": ...}."""
    resp = e.response
    if resp is None:
        return str(e)
    detail = ""
    try:
        body = resp.json()
        if isinstance(body, dict):
            detail = body.get("error") or body.get("message") or ""
    except ValueError:
        pass
    if isinstance(detail, str) and detail:
        return f"HTTP {resp.status_code}: {detail[:200]}"
    return f"HTTP {resp.status_code}"


# ---------------------------------------------------------------------------
# Card reads and writes across Wekan versions
#
# Behavior follows what the server returns, never a configured version:
# - Wekan 7.60: the list-scoped card GET answers 200 with an empty body for an archived
#   or missing card, there is no /api/cards/:id route, and reads carry no revision.
# - Wekan 13.x: that GET answers 404 instead; /api/cards/:id returns archived cards too;
#   every card read carries a "revision", and card PUT and the custom-field POST refuse
#   a write without If-Match: "<revision>" (428) or with a stale one (412).
# ---------------------------------------------------------------------------

def _card_url(board_id: str, list_id: str, card_id: str) -> str:
    return f"{WEKAN_URL}/api/boards/{board_id}/lists/{list_id}/cards/{card_id}"


def _read_card(session: requests.Session, board_id: str, list_id: str, card_id: str) -> Optional[dict]:
    """Read one card, archived or not. None when Wekan 7.60 gives an empty answer."""
    try:
        card = _http_get(session, _card_url(board_id, list_id, card_id))
    except requests.exceptions.HTTPError as e:
        if e.response is None or e.response.status_code != 404:
            raise
        # 13.x: archived or missing. The global read finds archived cards and raises 404
        # for a card that does not exist.
        card = _http_get(session, f"{WEKAN_URL}/api/cards/{card_id}")
    return card if isinstance(card, dict) and card.get("_id") else None


def _revision_header(card: Optional[dict]) -> dict:
    revision = card.get("revision") if isinstance(card, dict) else None
    return {"If-Match": f'"{revision}"'} if revision else {}


def _card_write(session: requests.Session, board_id: str, list_id: str, card_id: str,
                body, url: str = "", method: str = "PUT", card: Optional[dict] = None):
    """Write to a card, with the card's revision when the server uses revisions.

    body is a dict, or a function of the card read that returns the dict, for writes
    that depend on the card's current values (labelIds). card is a read the caller
    already made; it is used for the first attempt. A 412 means the card changed between
    the read and the write: read it again and retry once.
    """
    url = url or _card_url(board_id, list_id, card_id)
    send = _http_post if method == "POST" else _http_put
    for attempt in (1, 2):
        if card is None or attempt == 2:
            card = _read_card(session, board_id, list_id, card_id)
        payload = body(card) if callable(body) else body
        try:
            return send(session, url, extra_headers=_revision_header(card), json=payload)
        except requests.exceptions.HTTPError as e:
            if attempt == 1 and e.response is not None and e.response.status_code == 412:
                logger.warning("Card %s changed between read and write; reading it again", card_id)
                continue
            raise


def _not_board_members(session: requests.Session, board_id: str, user_ids: list) -> list:
    """The IDs in user_ids that are not members of the board (all of them if the board read fails).

    Wekan 13.x records naming a user who was never on the board as a blocked security event,
    which can disable the account making the call, so card member and assignee writes check first.
    """
    if not user_ids:
        return []
    board = _http_get(session, f"{WEKAN_URL}/api/boards/{board_id}")
    members = board.get("members") if isinstance(board, dict) else None
    known = {m.get("userId") for m in members or [] if isinstance(m, dict)}
    return [uid for uid in user_ids if uid not in known]


# ---------------------------------------------------------------------------
# Input validation helpers (Issue #8)
# ---------------------------------------------------------------------------

_ID_RE = re.compile(r"^[A-Za-z0-9]+$")


def _validate_id(value: str, name: str) -> str:
    """Validate a Wekan ID field. Raises ValueError on bad input."""
    if not value or not _ID_RE.match(value):
        raise ValueError(f"{name} must be a non-empty alphanumeric string, got: {value!r}")
    return value


def _validate_nonempty(value: str, name: str) -> str:
    """Validate a non-empty string field."""
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{name} must be a non-empty string, got: {value!r}")
    return stripped


def _validate_color(color: str) -> str:
    """Validate a card color against ALLOWED_COLORS."""
    color = _validate_nonempty(color, "color")
    if color not in ALLOWED_COLORS:
        raise ValueError(
            f"color must be one of {ALLOWED_COLORS}, got: {color!r}"
        )
    return color


# ---------------------------------------------------------------------------
# Swimlane helper (Issue #14)
# ---------------------------------------------------------------------------

def _get_swimlanes(board_id: str, session: requests.Session) -> list[dict]:
    """Get swimlanes for a board. Returns empty list on failure."""
    try:
        data = _http_get(session, f"{WEKAN_URL}/api/boards/{board_id}/swimlanes")
        if isinstance(data, list):
            return [{"id": s.get("_id"), "title": s.get("title")} for s in data]
        return []
    except Exception:
        logger.exception("Failed to fetch swimlanes for board %s", board_id)
        return []


# ---------------------------------------------------------------------------
# MCP Tools
# ---------------------------------------------------------------------------

@mcp.tool()
def test_connection() -> str:
    """Test connectivity to Wekan and return status."""
    session = _build_session()
    try:
        boards = _member_boards(session)
        return f"Connected. Access to {len(boards)} board(s)."
    except requests.exceptions.HTTPError as e:
        return f"HTTP error: {e.response.status_code}"
    except requests.exceptions.ConnectionError as e:
        return f"Connection failed: {e}"
    except Exception as e:
        return f"Connection failed: {e}"


def _member_boards(session) -> list[dict]:
    """Non-archived boards the configured user is a member of.

    GET /api/boards is not a list of accessible boards: Wekan returns only public
    boards to an admin and an error object to everyone else. GET
    /api/users/:userId/boards returns the user's own boards for admins and
    non-admins alike, so it is used first; /api/user is the fallback.
    """
    if USER_ID:
        data = _http_get(session, f"{WEKAN_URL}/api/users/{USER_ID}/boards")
        if isinstance(data, list):
            return [{"id": b.get("_id"), "title": b.get("title")} for b in data]
    data = _http_get(session, f"{WEKAN_URL}/api/user")
    result = []
    if isinstance(data, dict):
        for b in data.get("boards", []):
            if b.get("isActive"):
                board_id = b.get("boardId")
                try:
                    board_data = _http_get(session, f"{WEKAN_URL}/api/boards/{board_id}")
                    result.append({"id": board_id, "title": board_data.get("title", "")})
                except Exception:
                    result.append({"id": board_id, "title": ""})
    return result


@mcp.tool()
def list_boards() -> list[dict]:
    """List all accessible boards."""
    session = _build_session()
    try:
        return _member_boards(session)
    except requests.exceptions.HTTPError as e:
        return [{"error": _http_error(e)}]
    except requests.exceptions.ConnectionError as e:
        return [{"error": f"Connection failed: {e}"}]
    except Exception as e:
        return [{"error": str(e)}]


@mcp.tool()
def get_board(board_id: str) -> dict:
    """Get board details by ID."""
    _validate_id(board_id, "board_id")
    session = _build_session()
    try:
        board = _http_get(session, f"{WEKAN_URL}/api/boards/{board_id}")
        if isinstance(board, dict):
            result = {
                "id": board.get("_id"),
                "title": board.get("title"),
                "description": board.get("description"),
                "permission": board.get("permission"),
                "archived": bool(board.get("archived")),
            }
            if result["archived"]:
                # Archived boards are retired, not in use; list_boards leaves them out.
                result["archivedAt"] = board.get("archivedAt") or ""
                result["note"] = "ARCHIVED: this board is retired and not in active use."
            return result
        return {"error": "Unexpected response from Wekan API"}
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def get_lists(board_id: str) -> list[dict]:
    """Get all lists in a board."""
    _validate_id(board_id, "board_id")
    session = _build_session()
    try:
        lists = _http_get(session, f"{WEKAN_URL}/api/boards/{board_id}/lists")
        if isinstance(lists, list):
            return [{"id": l.get("_id"), "title": l.get("title"), "boardId": l.get("boardId")} for l in lists]
        return []
    except requests.exceptions.HTTPError as e:
        return [{"error": _http_error(e)}]
    except requests.exceptions.ConnectionError as e:
        return [{"error": f"Connection failed: {e}"}]
    except Exception as e:
        return [{"error": str(e)}]


@mcp.tool()
def get_list_wip_limit(board_id: str, list_id: str) -> dict:
    """Get the WIP (Work In Progress) limit settings for a list.

    Returns: {"value": int, "enabled": bool, "soft": bool}

    WIP limits control how many cards can be in a list. Read-only - MCP server
    cannot modify WIP limits.
    """
    _validate_id(board_id, "board_id")
    _validate_id(list_id, "list_id")
    session = _build_session()
    try:
        list_data = _http_get(session, f"{WEKAN_URL}/api/boards/{board_id}/lists/{list_id}")
        if isinstance(list_data, dict):
            wip = list_data.get("wipLimit") or {}
            return {
                "value": wip.get("value") or 0,
                "enabled": wip.get("enabled") or False,
                "soft": wip.get("soft") or False,
            }
        return {"value": 0, "enabled": False, "soft": False}
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def get_cards(board_id: str, list_id: str) -> list[dict]:
    """Get all cards in a list."""
    _validate_id(board_id, "board_id")
    _validate_id(list_id, "list_id")
    session = _build_session()
    try:
        cards = _http_get(session, f"{WEKAN_URL}/api/boards/{board_id}/lists/{list_id}/cards")
        if isinstance(cards, list):
            return [{"id": c.get("_id"), "title": c.get("title"), "listId": c.get("listId") or list_id} for c in cards]
        return []
    except requests.exceptions.HTTPError as e:
        return [{"error": _http_error(e)}]
    except requests.exceptions.ConnectionError as e:
        return [{"error": f"Connection failed: {e}"}]
    except Exception as e:
        return [{"error": str(e)}]


@mcp.tool()
def get_card(board_id: str, list_id: str, card_id: str) -> dict:
    """Get full card details including description, labels, due date, etc."""
    _validate_id(board_id, "board_id")
    _validate_id(list_id, "list_id")
    _validate_id(card_id, "card_id")
    session = _build_session()
    try:
        card = _http_get(session, f"{WEKAN_URL}/api/boards/{board_id}/lists/{list_id}/cards/{card_id}")
        if isinstance(card, dict):
            return {
                "id": card.get("_id"),
                "title": card.get("title"),
                "description": card.get("description") or "",
                "listId": card.get("listId") or list_id,
                "swimlaneId": card.get("swimlaneId") or "",
                "dueAt": card.get("dueAt") or "",
                "startAt": card.get("startAt") or "",
                "createdAt": card.get("createdAt") or "",
                "assignees": card.get("assignees") or [],
                "members": card.get("members") or [],
                "color": card.get("color") or "",
                "labelIds": card.get("labelIds") or [],
                "labels": card.get("labels") or [],
                "archived": bool(card.get("archived")),
            }
        return {"error": "Card not found, or archived (Wekan returns only cards that are not archived)"}
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def get_checklists(board_id: str, card_id: str) -> list[dict]:
    """Get checklists on a card."""
    _validate_id(board_id, "board_id")
    _validate_id(card_id, "card_id")
    session = _build_session()
    try:
        checklists = _http_get(session, f"{WEKAN_URL}/api/boards/{board_id}/cards/{card_id}/checklists")
        if isinstance(checklists, list):
            result = []
            for c in checklists:
                checklist_id = c.get("_id")
                title = c.get("title")
                items = c.get("items", [])
                if not items:
                    items = _get_checklist_items(board_id, card_id, checklist_id, session)
                result.append({"id": checklist_id, "title": title, "items": items})
            return result
        return []
    except requests.exceptions.HTTPError as e:
        return [{"error": _http_error(e)}]
    except requests.exceptions.ConnectionError as e:
        return [{"error": f"Connection failed: {e}"}]
    except Exception as e:
        return [{"error": str(e)}]


def _get_checklist_items(board_id: str, card_id: str, checklist_id: str, session: requests.Session) -> list[dict]:
    """Fetch all items for a checklist via individual endpoint."""
    try:
        url = f"{WEKAN_URL}/api/boards/{board_id}/cards/{card_id}/checklists/{checklist_id}"
        checklist = _http_get(session, url)
        if isinstance(checklist, dict):
            items = checklist.get("items", [])
            return [{"id": i.get("_id"), "title": i.get("title"), "isFinished": i.get("isFinished", False)} for i in items]
    except Exception:
        pass
    return []


@mcp.tool()
def get_checklist_item(board_id: str, card_id: str, checklist_id: str, item_id: str) -> dict:
    """Get a single checklist item by ID."""
    _validate_id(board_id, "board_id")
    _validate_id(card_id, "card_id")
    _validate_id(checklist_id, "checklist_id")
    _validate_id(item_id, "item_id")
    session = _build_session()
    try:
        session.headers.update({"Accept": "application/json"})
        item = _http_get(session, f"{WEKAN_URL}/api/boards/{board_id}/cards/{card_id}/checklists/{checklist_id}/items/{item_id}")
        if isinstance(item, dict):
            return {
                "id": item.get("_id"),
                "title": item.get("title"),
                "isFinished": item.get("isFinished", False),
            }
        return {"error": "Item not found"}
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def get_comment(board_id: str, card_id: str, comment_id: str) -> dict:
    """Get a single comment by ID."""
    _validate_id(board_id, "board_id")
    _validate_id(card_id, "card_id")
    _validate_id(comment_id, "comment_id")
    session = _build_session()
    try:
        comments = _http_get(session, f"{WEKAN_URL}/api/boards/{board_id}/cards/{card_id}/comments")
        if isinstance(comments, list):
            for c in comments:
                if c.get("_id") == comment_id:
                    return {
                        "id": c.get("_id"),
                        "text": c.get("comment"),
                        "authorId": c.get("authorId"),
                    }
        return {"error": "Comment not found"}
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def add_checklist(board_id: str, card_id: str, title: str) -> dict:
    """Add a checklist to a card."""
    _validate_id(board_id, "board_id")
    _validate_id(card_id, "card_id")
    _validate_nonempty(title, "title")
    session = _build_session()
    try:
        checklist = _http_post(
            session,
            f"{WEKAN_URL}/api/boards/{board_id}/cards/{card_id}/checklists",
            json={"title": title},
        )
        if isinstance(checklist, dict):
            return {"id": checklist.get("_id"), "title": checklist.get("title")}
        return {"error": "Unexpected response from Wekan API"}
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def add_checklist_item(board_id: str, card_id: str, checklist_id: str, text: str) -> dict:
    """Add an item to a checklist."""
    _validate_id(board_id, "board_id")
    _validate_id(card_id, "card_id")
    _validate_id(checklist_id, "checklist_id")
    _validate_nonempty(text, "text")
    session = _build_session()
    try:
        item = _http_post(
            session,
            f"{WEKAN_URL}/api/boards/{board_id}/cards/{card_id}/checklists/{checklist_id}/items",
            json={"title": text},
        )
        if isinstance(item, dict):
            return {"id": item.get("_id"), "title": text}
        return {"error": "Unexpected response from Wekan API"}
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def add_checklist_items(board_id: str, card_id: str, checklist_id: str, items: list[str]) -> dict:
    """Add multiple items to a checklist in a single tool call.

    Unlike add_checklist_item, this accepts a list of item texts and creates
    them sequentially in one tool invocation. Use this when adding many items
    to avoid parallel tool call contention on the MCP stdio transport.
    """
    _validate_id(board_id, "board_id")
    _validate_id(card_id, "card_id")
    _validate_id(checklist_id, "checklist_id")
    if not isinstance(items, list) or not items:
        return {"error": "items must be a non-empty list of strings"}
    session = _build_session()
    created = []
    errors = []
    for text in items:
        if not text.strip():
            errors.append({"text": text, "error": "empty text"})
            continue
        try:
            item = _http_post(
                session,
                f"{WEKAN_URL}/api/boards/{board_id}/cards/{card_id}/checklists/{checklist_id}/items",
                json={"title": text},
            )
            if isinstance(item, dict):
                created.append({"id": item.get("_id"), "title": text})
            else:
                errors.append({"text": text, "error": "unexpected response"})
        except requests.exceptions.HTTPError as e:
            errors.append({"text": text, "error": _http_error(e)})
        except requests.exceptions.ConnectionError as e:
            errors.append({"text": text, "error": f"Connection failed: {e}"})
        except Exception as e:
            errors.append({"text": text, "error": str(e)})
    return {"created": len(created), "items": created, "errors": errors}


@mcp.tool()
def create_list(board_id: str, title: str) -> dict:
    """Create a new list in a board."""
    _validate_id(board_id, "board_id")
    _validate_nonempty(title, "title")
    session = _build_session()
    try:
        # An empty swimlaneId keeps the list on every swimlane in Wekan 13.x, which otherwise
        # ties a new list to the board's default swimlane; 7.60 reads only the title.
        lst = _http_post(session, f"{WEKAN_URL}/api/boards/{board_id}/lists", json={"title": title, "swimlaneId": ""})
        if isinstance(lst, dict):
            return {"id": lst.get("_id"), "title": lst.get("title")}
        return {"error": "Unexpected response from Wekan API"}
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def add_card(board_id: str, list_id: str, title: str, description: str = "", swimlane_id: str = "") -> dict:
    """Add a new card to a list."""
    _validate_id(board_id, "board_id")
    _validate_id(list_id, "list_id")
    _validate_nonempty(title, "title")
    session = _build_session()

    # Resolve swimlane if not provided (Issue #5)
    effective_swimlane = swimlane_id.strip() if swimlane_id.strip() else None
    if not effective_swimlane:
        swimlanes = _get_swimlanes(board_id, session)
        if not swimlanes:
            return {"error": "No swimlane found for board — board may be empty or inaccessible"}
        # Use the first default swimlane but log a warning so the user knows
        effective_swimlane = swimlanes[0]["id"]
        logger.warning(
            "swimlane_id not provided; auto-selected default swimlane '%s' for board '%s'. "
            "Pass swimlane_id explicitly to avoid ambiguity.",
            effective_swimlane,
            board_id,
        )

    try:
        card = _http_post(
            session,
            f"{WEKAN_URL}/api/boards/{board_id}/lists/{list_id}/cards",
            json={
                "authorId": USER_ID,
                "title": title,
                "description": description,
                "swimlaneId": effective_swimlane,
            },
        )
        if isinstance(card, dict):
            return {"id": card.get("_id"), "title": card.get("title"), "listId": card.get("listId")}
        return {"error": "Unexpected response from Wekan API"}
    except requests.exceptions.HTTPError as e:
        return {"error": f"HTTP {e.response.status_code}: {e.response.text[:100]}"}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def update_card(board_id: str, list_id: str, card_id: str, title: str = "", description: str = "", color: str = "") -> dict:
    """Update a card's title, description, and/or color."""
    _validate_id(board_id, "board_id")
    _validate_id(list_id, "list_id")
    _validate_id(card_id, "card_id")
    session = _build_session()
    try:
        payload = {}
        if title:
            payload["title"] = title
        if description:
            payload["description"] = description
        if color:
            _validate_color(color)
            payload["color"] = color
        if not payload:
            return {"error": "At least one of title, description, or color must be provided"}
        card = _card_write(session, board_id, list_id, card_id, payload)
        if isinstance(card, dict):
            return {"id": card.get("_id"), "title": card.get("title") or title or None}
        return {"error": "Unexpected response from Wekan API"}
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


def _set_card_archived(board_id: str, list_id: str, card_id: str, archived: bool) -> dict:
    """Archive or restore a card through the card update endpoint."""
    session = _build_session()
    # Wekan 7.60 tests `if (req.body.archive)`, so the value must be the string "true"/"false";
    # 13.x reads the same strings. Restoring reads the archived card through _read_card.
    _card_write(session, board_id, list_id, card_id, {"archive": "true" if archived else "false"})
    return {"id": card_id, "archived": archived}


@mcp.tool()
def archive_card(board_id: str, list_id: str, card_id: str) -> dict:
    """Archive a card. Reversible: restore_card brings it back, as does Wekan's Archive view.

    Archive is the normal way to take a card off the board. A card must be archived
    before delete_card will remove it.
    """
    _validate_id(board_id, "board_id")
    _validate_id(list_id, "list_id")
    _validate_id(card_id, "card_id")
    try:
        return _set_card_archived(board_id, list_id, card_id, True)
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def restore_card(board_id: str, list_id: str, card_id: str) -> dict:
    """Restore an archived card to its list."""
    _validate_id(board_id, "board_id")
    _validate_id(list_id, "list_id")
    _validate_id(card_id, "card_id")
    try:
        return _set_card_archived(board_id, list_id, card_id, False)
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def delete_card(board_id: str, list_id: str, card_id: str) -> dict:
    """Permanently delete an ARCHIVED card, with its comments, checklists and attachments.

    Deletion cannot be undone. Only for a card created by mistake: call archive_card
    first. A card that is not archived is refused.
    """
    _validate_id(board_id, "board_id")
    _validate_id(list_id, "list_id")
    _validate_id(card_id, "card_id")
    session = _build_session()
    removed = {"checklist_items": 0, "checklists": 0, "comments": 0}
    try:
        card = _read_card(session, board_id, list_id, card_id)
        if card is not None and not card.get("archived"):
            return {
                "deleted": False,
                "error": "Card is not archived. Call archive_card first; delete_card only removes archived cards.",
            }
        if card is not None:
            # Wekan 13.x: the archived card came from the global read. Its DELETE removes the
            # card, then its checklists, checklist items, comments and attachments. A DELETE
            # naming another board or list is refused and recorded as a security event that
            # can disable the account, so check the card's own board and list first.
            if card.get("boardId", board_id) != board_id or card.get("listId", list_id) != list_id:
                return {
                    "deleted": False,
                    "error": f"Card {card_id} is on board {card.get('boardId')}, list {card.get('listId')}, "
                             f"not board {board_id}, list {list_id}; nothing was deleted",
                }
            _http_delete(session, _card_url(board_id, list_id, card_id))
            return {"deleted": True, "id": card_id, "removed": "checklists, comments and attachments, by Wekan with the card"}
        # Wekan 7.60 (empty read for an archived card): its card DELETE removes the card first,
        # then its children; each child's remove hook looks the card up, finds nothing and
        # throws, which leaves the children orphaned. Remove checklist items, checklists and
        # comments while the card still exists.
        base = f"{WEKAN_URL}/api/boards/{board_id}/cards/{card_id}"
        for checklist in _http_get(session, f"{base}/checklists") or []:
            checklist_id = checklist.get("_id")
            items = checklist.get("items") or _get_checklist_items(board_id, card_id, checklist_id, session)
            for item in items:
                item_id = item.get("_id") or item.get("id")
                _http_delete(session, f"{base}/checklists/{checklist_id}/items/{item_id}")
                removed["checklist_items"] += 1
            _http_delete(session, f"{base}/checklists/{checklist_id}")
            removed["checklists"] += 1
        for comment in _http_get(session, f"{base}/comments") or []:
            _http_delete(session, f"{base}/comments/{comment.get('_id')}")
            removed["comments"] += 1
        _http_delete(session, f"{WEKAN_URL}/api/boards/{board_id}/lists/{list_id}/cards/{card_id}")
        return {"deleted": True, "id": card_id, "removed": removed}
    except requests.exceptions.HTTPError as e:
        return {
            "deleted": False,
            "error": f"HTTP {e.response.status_code} from {e.request.method} {e.request.url}: {e.response.text[:200]}",
            "removed_before_error": removed,
        }
    except Exception as e:
        return {"deleted": False, "error": str(e), "removed_before_error": removed}


@mcp.tool()
def move_card(board_id: str, from_list_id: str, to_list_id: str, card_id: str, position: str = "top") -> dict:
    """Move a card to a different list.
    
    Args:
        board_id: The board ID
        from_list_id: Source list ID
        to_list_id: Destination list ID
        card_id: The card ID to move
        position: "top", "bottom", or a numeric sort value (negative = top of list)
    """
    _validate_id(board_id, "board_id")
    _validate_id(from_list_id, "from_list_id")
    _validate_id(to_list_id, "to_list_id")
    _validate_id(card_id, "card_id")
    session = _build_session()
    
    try:
        sort_value = -999999 if position == "top" else (999999 if position == "bottom" else int(position))
    except ValueError:
        sort_value = 0
    
    try:
        written = _card_write(session, board_id, from_list_id, card_id, {"listId": to_list_id, "sort": sort_value})
        card = _read_card(session, board_id, to_list_id, card_id)
        # Wekan 13.x puts every moved card at the top of its new list and ignores the sort
        # sent with the move; 7.60 honors it. Set the position in a second write when needed.
        if position != "top" and isinstance(card, dict) and card.get("sort") != sort_value:
            logger.warning("Wekan placed moved card %s at sort %s; setting %s", card_id, card.get("sort"), sort_value)
            _card_write(session, board_id, to_list_id, card_id, {"sort": sort_value}, card=card)
            card = _read_card(session, board_id, to_list_id, card_id)
        card = card if isinstance(card, dict) else written
        if isinstance(card, dict):
            return {"id": card.get("_id"), "title": card.get("title"), "listId": card.get("listId"), "sort": card.get("sort")}
        return {"error": "Unexpected response from Wekan API"}
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def search_cards(board_id: str, query: str) -> list[dict]:
    """Search cards in a board by title/description.

    Fetches all cards and filters client-side (Wekan doesn't support
    server-side ?query= filtering on the cards endpoint).
    """
    _validate_id(board_id, "board_id")
    _validate_nonempty(query, "query")
    session = _build_session()
    try:
        lists = _get_lists_cached(board_id, session)
        results = []
        query_lower = query.lower()
        for lst in lists:
            list_id = lst.get("id")
            if not list_id:
                continue
            url = f"{WEKAN_URL}/api/boards/{board_id}/lists/{list_id}/cards"
            cards = _http_get(session, url)
            if isinstance(cards, list):
                for c in cards:
                    title = c.get("title", "")
                    description = c.get("description", "")
                    if query_lower in title.lower() or query_lower in description.lower():
                        results.append({
                            "id": c.get("_id"),
                            "title": title,
                            "listId": list_id,
                        })
        return results
    except requests.exceptions.HTTPError as e:
        return [{"error": _http_error(e)}]
    except requests.exceptions.ConnectionError as e:
        return [{"error": f"Connection failed: {e}"}]
    except Exception as e:
        return [{"error": str(e)}]


def _get_lists_cached(board_id: str, session: requests.Session) -> list[dict]:
    """Fetch lists once and cache in session (lightweight cache)."""
    cache_key = f"_lists_{board_id}"
    if not hasattr(session, cache_key):
        data = _http_get(session, f"{WEKAN_URL}/api/boards/{board_id}/lists")
        if isinstance(data, list):
            setattr(session, cache_key, [{"id": l.get("_id"), "title": l.get("title"), "boardId": l.get("boardId")} for l in data])
        else:
            setattr(session, cache_key, None)
    result = getattr(session, cache_key, None)
    return result if result is not None else []


@mcp.tool()
def get_comments(board_id: str, card_id: str) -> list[dict]:
    """Get comments on a card."""
    _validate_id(board_id, "board_id")
    _validate_id(card_id, "card_id")
    session = _build_session()
    try:
        comments = _http_get(session, f"{WEKAN_URL}/api/boards/{board_id}/cards/{card_id}/comments")
        if isinstance(comments, list):
            return [{"id": c.get("_id"), "text": c.get("comment"), "authorId": c.get("authorId")} for c in comments]
        return []
    except requests.exceptions.HTTPError as e:
        return [{"error": _http_error(e)}]
    except requests.exceptions.ConnectionError as e:
        return [{"error": f"Connection failed: {e}"}]
    except Exception as e:
        return [{"error": str(e)}]


@mcp.tool()
def add_comment(board_id: str, card_id: str, text: str) -> dict:
    """Add a comment to a card."""
    _validate_id(board_id, "board_id")
    _validate_id(card_id, "card_id")
    _validate_nonempty(text, "text")
    session = _build_session()
    try:
        comment = _http_post(
            session,
            f"{WEKAN_URL}/api/boards/{board_id}/cards/{card_id}/comments",
            json={"comment": text, "authorId": USER_ID},
        )
        if isinstance(comment, dict):
            return {"id": comment.get("_id")}
        return {"error": "Unexpected response from Wekan API"}
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def get_custom_fields(board_id: str) -> list[dict]:
    """Get custom fields defined on a board."""
    _validate_id(board_id, "board_id")
    session = _build_session()
    try:
        fields = _http_get(session, f"{WEKAN_URL}/api/boards/{board_id}/custom-fields")
        if isinstance(fields, list):
            return [{"id": f.get("_id"), "name": f.get("name"), "type": f.get("type")} for f in fields]
        return []
    except requests.exceptions.HTTPError as e:
        return [{"error": _http_error(e)}]
    except requests.exceptions.ConnectionError as e:
        return [{"error": f"Connection failed: {e}"}]
    except Exception as e:
        return [{"error": str(e)}]


@mcp.tool()
def set_custom_field(board_id: str, list_id: str, card_id: str, field_id: str, value: str) -> dict:
    """Set a custom field value on a card."""
    _validate_id(board_id, "board_id")
    _validate_id(list_id, "list_id")
    _validate_id(card_id, "card_id")
    _validate_id(field_id, "field_id")
    _validate_nonempty(value, "value")
    session = _build_session()
    try:
        _card_write(
            session, board_id, list_id, card_id, {"_id": field_id, "value": value},
            url=f"{_card_url(board_id, list_id, card_id)}/customFields/{field_id}",
            method="POST",
        )
        return {"fieldId": field_id, "value": value}
    except requests.exceptions.HTTPError as e:
        if e.response is not None and e.response.status_code == 409:
            return {"error": f"Custom field {field_id} is not on this card; add it to the card in Wekan first"}
        return {"error": _http_error(e)}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


# ---------------------------------------------------------------------------
# Card color tools (v0.1.2)
# ---------------------------------------------------------------------------

@mcp.tool()
def get_allowed_colors() -> dict:
    """Get the list of allowed card colors for the target Wekan instance."""
    return {"colors": ALLOWED_COLORS}


@mcp.tool()
def get_card_color(board_id: str, list_id: str, card_id: str) -> dict:
    """Get the color of a card."""
    _validate_id(board_id, "board_id")
    _validate_id(list_id, "list_id")
    _validate_id(card_id, "card_id")
    session = _build_session()
    try:
        card = _http_get(session, f"{WEKAN_URL}/api/boards/{board_id}/lists/{list_id}/cards/{card_id}")
        if isinstance(card, dict):
            return {"color": card.get("color") or ""}
        return {"color": ""}
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def set_card_color(board_id: str, list_id: str, card_id: str, color: str) -> dict:
    """Set the color of a card.

    Args:
        board_id: The board ID
        list_id: The list ID
        card_id: The card ID
        color: A valid Wekan color name from get_allowed_colors()
    """
    _validate_id(board_id, "board_id")
    _validate_id(list_id, "list_id")
    _validate_id(card_id, "card_id")
    _validate_color(color)
    session = _build_session()
    try:
        card = _card_write(session, board_id, list_id, card_id, {"color": color})
        if isinstance(card, dict):
            return {"id": card.get("_id"), "color": card.get("color") or color}
        return {"id": card_id, "color": color}
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def get_card_due_date(board_id: str, list_id: str, card_id: str) -> dict:
    """Get the due date (dueAt) of a card."""
    _validate_id(board_id, "board_id")
    _validate_id(list_id, "list_id")
    _validate_id(card_id, "card_id")
    session = _build_session()
    try:
        card = _http_get(session, f"{WEKAN_URL}/api/boards/{board_id}/lists/{list_id}/cards/{card_id}")
        if isinstance(card, dict):
            return {"dueAt": card.get("dueAt") or ""}
        return {"dueAt": ""}
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def set_card_due_date(board_id: str, list_id: str, card_id: str, due_at: str) -> dict:
    """Set the due date of a card.

    Args:
        board_id: The board ID
        list_id: The list ID
        card_id: The card ID
        due_at: ISO 8601 datetime string (e.g., "2026-05-01T17:00:00.000Z")
               Use empty string to clear the due date.
    """
    _validate_id(board_id, "board_id")
    _validate_id(list_id, "list_id")
    _validate_id(card_id, "card_id")
    session = _build_session()
    try:
        card = _card_write(session, board_id, list_id, card_id, {"dueAt": due_at})
        if isinstance(card, dict):
            return {"id": card.get("_id"), "dueAt": card.get("dueAt", due_at) or ""}
        return {"id": card_id, "dueAt": due_at}
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def get_card_members(board_id: str, list_id: str, card_id: str) -> dict:
    """Get user IDs of members (involved users) on a card."""
    _validate_id(board_id, "board_id")
    _validate_id(list_id, "list_id")
    _validate_id(card_id, "card_id")
    session = _build_session()
    try:
        card = _http_get(session, f"{WEKAN_URL}/api/boards/{board_id}/lists/{list_id}/cards/{card_id}")
        if isinstance(card, dict):
            return {"members": card.get("members") or []}
        return {"members": []}
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def set_card_members(board_id: str, list_id: str, card_id: str, member_ids: list[str]) -> dict:
    """Set members (involved users) on a card.

    Args:
        board_id: The board ID
        list_id: The list ID
        card_id: The card ID
        member_ids: List of user IDs to set as members
    """
    _validate_id(board_id, "board_id")
    _validate_id(list_id, "list_id")
    _validate_id(card_id, "card_id")
    if not isinstance(member_ids, list):
        return {"error": "member_ids must be a list of user IDs"}
    for uid in member_ids:
        _validate_id(uid, "member_ids")
    session = _build_session()
    try:
        strangers = _not_board_members(session, board_id, member_ids)
        if strangers:
            return {"error": f"Not members of board {board_id}: {', '.join(strangers)}. "
                              "Use get_board_users for valid IDs; nothing was changed."}
        card = _card_write(session, board_id, list_id, card_id, {"members": member_ids})
        if isinstance(card, dict):
            return {"id": card.get("_id"), "members": card.get("members", member_ids) or []}
        return {"id": card_id, "members": member_ids}
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def get_card_assignees(board_id: str, list_id: str, card_id: str) -> dict:
    """Get user IDs of assignees on a card."""
    _validate_id(board_id, "board_id")
    _validate_id(list_id, "list_id")
    _validate_id(card_id, "card_id")
    session = _build_session()
    try:
        card = _http_get(session, f"{WEKAN_URL}/api/boards/{board_id}/lists/{list_id}/cards/{card_id}")
        if isinstance(card, dict):
            return {"assignees": card.get("assignees") or []}
        return {"assignees": []}
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def set_card_assignees(board_id: str, list_id: str, card_id: str, assignee_ids: list[str]) -> dict:
    """Set assignees on a card.

    Note: Wekan API supports maximum 1 assignee. If more than 1 ID provided,
    returns error. Use an empty list to clear assignees.

    Args:
        board_id: The board ID
        list_id: The list ID
        card_id: The card ID
        assignee_ids: List of user IDs to set as assignees (max 1)
    """
    _validate_id(board_id, "board_id")
    _validate_id(list_id, "list_id")
    _validate_id(card_id, "card_id")
    if not isinstance(assignee_ids, list):
        return {"error": "assignee_ids must be a list of user IDs"}
    if len(assignee_ids) > 1:
        return {"error": "Wekan API supports maximum 1 assignee. Provided list has more than 1 ID."}
    for uid in assignee_ids:
        _validate_id(uid, "assignee_ids")
    session = _build_session()
    try:
        strangers = _not_board_members(session, board_id, assignee_ids)
        if strangers:
            return {"error": f"Not members of board {board_id}: {', '.join(strangers)}. "
                              "Use get_board_users for valid IDs; nothing was changed."}
        card = _card_write(session, board_id, list_id, card_id, {"assignees": assignee_ids})
        if isinstance(card, dict):
            return {"id": card.get("_id"), "assignees": card.get("assignees", assignee_ids) or []}
        return {"id": card_id, "assignees": assignee_ids}
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


# ---------------------------------------------------------------------------
# Board label tools (v0.1.2)
# ---------------------------------------------------------------------------

@mcp.tool()
def get_board_labels(board_id: str) -> list[dict]:
    """Get labels defined on a board."""
    _validate_id(board_id, "board_id")
    session = _build_session()
    try:
        board = _http_get(session, f"{WEKAN_URL}/api/boards/{board_id}")
        if isinstance(board, dict):
            labels = board.get("labels") or []
            return [
                {"id": lb.get("_id"), "name": lb.get("name", ""), "color": lb.get("color", "")}
                for lb in labels
            ]
        return []
    except requests.exceptions.HTTPError as e:
        return [{"error": _http_error(e)}]
    except requests.exceptions.ConnectionError as e:
        return [{"error": f"Connection failed: {e}"}]
    except Exception as e:
        return [{"error": str(e)}]


@mcp.tool()
def get_board_users(board_id: str) -> list[dict]:
    """Get all users on a board.

    Use the returned user IDs with set_card_members or set_card_assignees.
    """
    _validate_id(board_id, "board_id")
    session = _build_session()
    try:
        # Wekan 13.x: one call with usernames, open to any board member.
        try:
            members = _http_get(session, f"{WEKAN_URL}/api/boards/{board_id}/members")
        except requests.exceptions.HTTPError as e:
            if e.response is None or e.response.status_code not in (404, 405):
                raise
            members = None
        except ValueError:  # a non-JSON answer: no such route
            members = None
        if isinstance(members, list):
            return [
                {
                    "id": m.get("userId"),
                    "username": m.get("username") or "",
                    "fullname": m.get("fullname") or "",
                    "isAdmin": m.get("role") == "board-admin",
                    "isActive": bool(m.get("isActive")),
                    "isWorker": m.get("role") == "worker",
                }
                for m in members
                if isinstance(m, dict) and m.get("userId")
            ]
        # Wekan 7.60: no members route. Board members, then each user (usernames need a site admin).
        logger.warning("No /api/boards/%s/members route; reading board members one user at a time", board_id)
        board = _http_get(session, f"{WEKAN_URL}/api/boards/{board_id}")
        if not isinstance(board, dict):
            return []
        board_members = board.get("members") or []
        if not board_members:
            return []
        result = []
        for m in board_members:
            user_id = m.get("userId")
            if not user_id:
                continue
            user_data = _http_get(session, f"{WEKAN_URL}/api/users/{user_id}")
            username = ""
            if isinstance(user_data, dict) and not user_data.get("error"):
                username = user_data.get("username") or ""
            result.append({
                "id": user_id,
                "username": username,
                "isAdmin": m.get("isAdmin", False),
                "isActive": m.get("isActive", False),
                "isWorker": m.get("isWorker", False),
            })
        return result
    except requests.exceptions.HTTPError as e:
        return [{"error": _http_error(e)}]
    except requests.exceptions.ConnectionError as e:
        return [{"error": f"Connection failed: {e}"}]
    except Exception as e:
        return [{"error": str(e)}]


@mcp.tool()
def add_board_label(board_id: str, name: str, color: str) -> dict:
    """Add a label to a board.

    Args:
        board_id: The board ID
        name: Label name (shown on cards)
        color: A valid Wekan color name from get_allowed_colors()
    """
    _validate_id(board_id, "board_id")
    _validate_nonempty(name, "name")
    _validate_color(color)
    session = _build_session()
    try:
        resp = _http_put(
            session,
            f"{WEKAN_URL}/api/boards/{board_id}/labels",
            json={"label": {"name": name, "color": color}},
        )
        if resp is None:
            return {"error": "Empty response — label may already exist"}
        if isinstance(resp, dict):
            return {"id": resp.get("_id") or str(resp), "name": name, "color": color}
        if isinstance(resp, str):
            return {"id": resp, "name": name, "color": color}
        return {"name": name, "color": color}
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


# ---------------------------------------------------------------------------
# Card label tools (v0.1.2)
# ---------------------------------------------------------------------------

@mcp.tool()
def add_card_label(board_id: str, list_id: str, card_id: str, label_id: str) -> dict:
    """Add a board label to a card.

    Args:
        board_id: The board ID
        list_id: The list ID
        card_id: The card ID
        label_id: The board label ID to add (from get_board_labels)
    """
    _validate_id(board_id, "board_id")
    _validate_id(list_id, "list_id")
    _validate_id(card_id, "card_id")
    _validate_id(label_id, "label_id")
    session = _build_session()
    try:
        card = _read_card(session, board_id, list_id, card_id)
        if not isinstance(card, dict):
            return {"error": "Failed to fetch card"}
        current_ids = card.get("labelIds") or []
        if label_id in current_ids:
            return {"id": card_id, "labelIds": current_ids}
        sent = {}

        def body(fresh):
            ids = (fresh or {}).get("labelIds") or []
            sent["labelIds"] = ids if label_id in ids else ids + [label_id]
            return {"labelIds": sent["labelIds"]}

        card = _card_write(session, board_id, list_id, card_id, body, card=card)
        return {"id": card_id, "labelIds": card.get("labelIds") or sent["labelIds"] if isinstance(card, dict) else sent["labelIds"]}
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def remove_card_label(board_id: str, list_id: str, card_id: str, label_id: str) -> dict:
    """Remove a board label from a card.

    Args:
        board_id: The board ID
        list_id: The list ID
        card_id: The card ID
        label_id: The board label ID to remove
    """
    _validate_id(board_id, "board_id")
    _validate_id(list_id, "list_id")
    _validate_id(card_id, "card_id")
    _validate_id(label_id, "label_id")
    session = _build_session()
    try:
        card = _read_card(session, board_id, list_id, card_id)
        if not isinstance(card, dict):
            return {"error": "Failed to fetch card"}
        current_ids = card.get("labelIds") or []
        if label_id not in current_ids:
            return {"id": card_id, "labelIds": current_ids}
        sent = {}

        def body(fresh):
            sent["labelIds"] = [lid for lid in ((fresh or {}).get("labelIds") or []) if lid != label_id]
            return {"labelIds": sent["labelIds"]}

        card = _card_write(session, board_id, list_id, card_id, body, card=card)
        return {"id": card_id, "labelIds": card.get("labelIds") or sent["labelIds"] if isinstance(card, dict) else sent["labelIds"]}
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


# ---------------------------------------------------------------------------
# Checklist item tools (v0.1.5)
# ---------------------------------------------------------------------------

@mcp.tool()
def update_checklist_item(board_id: str, card_id: str, checklist_id: str, item_id: str, is_finished: Optional[bool] = None, title: str = "") -> dict:
    """Update a checklist item's completion state or title.

    Args:
        board_id: The board ID
        card_id: The card ID
        checklist_id: The checklist ID
        item_id: The item ID
        is_finished: Set to True to check, False to uncheck (optional)
        title: New title text (optional)
    """
    _validate_id(board_id, "board_id")
    _validate_id(card_id, "card_id")
    _validate_id(checklist_id, "checklist_id")
    _validate_id(item_id, "item_id")
    if is_finished is None and not title:
        return {"error": "At least one of is_finished or title must be provided"}
    if title:
        _validate_nonempty(title, "title")
    session = _build_session()
    try:
        payload = {}
        if is_finished is not None:
            payload["isFinished"] = is_finished
        if title:
            payload["title"] = title
        result = _http_put(
            session,
            f"{WEKAN_URL}/api/boards/{board_id}/cards/{card_id}/checklists/{checklist_id}/items/{item_id}",
            json=payload,
        )
        if isinstance(result, dict):
            return {"id": result.get("_id"), "isFinished": is_finished, "title": title}
        return {"id": item_id, "isFinished": is_finished, "title": title}
    except requests.exceptions.HTTPError as e:
        return {"error": _http_error(e)}
    except requests.exceptions.ConnectionError as e:
        return {"error": f"Connection failed: {e}"}
    except Exception as e:
        return {"error": str(e)}


@mcp.tool()
def delete_checklist_item(board_id: str, card_id: str, checklist_id: str, item_id: str) -> bool:
    """Delete a checklist item."""
    _validate_id(board_id, "board_id")
    _validate_id(card_id, "card_id")
    _validate_id(checklist_id, "checklist_id")
    _validate_id(item_id, "item_id")
    session = _build_session()
    try:
        return _http_delete(
            session,
            f"{WEKAN_URL}/api/boards/{board_id}/cards/{card_id}/checklists/{checklist_id}/items/{item_id}",
        )
    except Exception:
        return False


@mcp.tool()
def delete_checklist(board_id: str, card_id: str, checklist_id: str) -> bool:
    """Delete a checklist from a card.

    Note: Editing checklist titles is not supported by the Wekan API.
    Delete and recreate the checklist manually if needed.
    """
    _validate_id(board_id, "board_id")
    _validate_id(card_id, "card_id")
    _validate_id(checklist_id, "checklist_id")
    session = _build_session()
    try:
        _http_delete(
            session,
            f"{WEKAN_URL}/api/boards/{board_id}/cards/{card_id}/checklists/{checklist_id}",
        )
        return True
    except Exception:
        return False


if __name__ == "__main__":
    mcp.run()