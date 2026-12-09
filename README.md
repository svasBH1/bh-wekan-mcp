# Wekan MCP Server

MCP server for Wekan integration. Enables AI agents to interface with
Wekan project boards via Model Context Protocol.

---

## Prerequisites

- **OS:** Linux

---

## Quick Install

```bash
bash install.sh
```

This installs to `/opt/wekan-mcp`, creates a Python venv, and copies .env credentials.

---

## AI Agent Integration

Add to your MCP client config (shown for OpenCode):

```json
{
  "mcp": {
    "wekan": {
      "type": "local",
      "command": ["/opt/wekan-mcp/venv/bin/python", "/opt/wekan-mcp/server.py"],
      "enabled": true,
      "timeout": 30000
    }
  }
}
```

This goes in your `opencode.json` (or `opencode.jsonc`) config file.

The server reads `.env` from its working directory (`/opt/wekan-mcp`). No env vars need to be passed explicitly.

---

## Configuration

After `install.sh` completes, edit credentials:

```bash
nano /opt/wekan-mcp/.env
```

```
WEKAN_URL=https://wekan.example.com
WEKAN_API_TOKEN=your_token_here
WEKAN_USER_ID=your_user_id_here
```

- `WEKAN_URL` — Wekan instance URL
- `WEKAN_API_TOKEN` — Bearer token from `POST /users/login` (Wekan password accounts) or the DDP login (LDAP accounts, `setup_wekan.py --ldap`)
- `WEKAN_USER_ID` — Service account user ID (required for card/comment authorship)

### Generating Credentials

For interactive token capture:

```bash
cd /opt/wekan-mcp
python3 setup_wekan.py
```

For an account that signs in through LDAP, add `--ldap`. Wekan's `POST /users/login` checks only Wekan's own passwords, so it rejects LDAP accounts. With `--ldap` the script signs in the way the web client does, through the Meteor DDP `login` method on the `/websocket` endpoint, and writes the returned token to `.env`:

```bash
cd /opt/wekan-mcp
venv/bin/python setup_wekan.py --ldap
```

Either way, the script prints when the token expires (Wekan's `accounts-common-login-expiration-in-days`, default 90). Run it again before then.

### Verify Credentials

```bash
cd /opt/wekan-mcp
python3 setup_wekan.py --validate
```

### Security

- Never commit `.env`; it holds the API token. `.gitignore` excludes it
- Give the server its own Wekan service account with only the access it needs
- Point `WEKAN_URL` at HTTPS only; the login call sends the password in the request body
- Restrict the file: `chmod 600 .env`
- If a token is exposed, issue a new one with `POST /users/login` and update `.env`

---

## MCP Tools

| Tool | Parameters | Description |
|------|------------|-------------|
| `test_connection` | — | Test connectivity to Wekan |
| `list_boards` | — | List all accessible boards |
| `get_board` | `board_id` | Get board details |
| `get_lists` | `board_id` | Get all lists in a board |
| `get_cards` | `board_id`, `list_id` | Get all cards in a list |
| `get_card` | `board_id`, `list_id`, `card_id` | Get full card details |
| `add_card` | `board_id`, `list_id`, `title`, `description?` | Add a new card |
| `update_card` | `board_id`, `list_id`, `card_id`, `title?`, `description?`, `color?` | Update card |
| `archive_card` | `board_id`, `list_id`, `card_id` | Archive a card (reversible) |
| `restore_card` | `board_id`, `list_id`, `card_id` | Restore an archived card |
| `delete_card` | `board_id`, `list_id`, `card_id` | Permanently delete an archived card; refuses a card that is not archived |
| `move_card` | `board_id`, `from_list_id`, `to_list_id`, `card_id`, `position?` | Move card |
| `create_list` | `board_id`, `title` | Create a new list |
| `search_cards` | `board_id`, `query` | Search cards by title/description |
| `get_checklists` | `board_id`, `card_id` | Get checklists with items |
| `get_checklist_item` | `board_id`, `card_id`, `checklist_id`, `item_id` | Get checklist item |
| `add_checklist` | `board_id`, `card_id`, `title` | Add checklist to card |
| `add_checklist_item` | `board_id`, `card_id`, `checklist_id`, `text` | Add item to checklist |
| `update_checklist_item` | `board_id`, `card_id`, `checklist_id`, `item_id`, `is_finished?`, `title?` | Update item |
| `delete_checklist_item` | `board_id`, `card_id`, `checklist_id`, `item_id` | Delete item |
| `get_comments` | `board_id`, `card_id` | Get comments on card |
| `add_comment` | `board_id`, `card_id`, `text` | Add comment |
| `get_custom_fields` | `board_id` | Get custom fields on board |
| `set_custom_field` | `board_id`, `list_id`, `card_id`, `field_id`, `value` | Set custom field |
| `get_allowed_colors` | — | Get 25 valid card colors |
| `get_card_color` | `board_id`, `list_id`, `card_id` | Get card color |
| `set_card_color` | `board_id`, `list_id`, `card_id`, `color` | Set card color |
| `get_board_labels` | `board_id` | Get board labels |
| `add_board_label` | `board_id`, `name`, `color` | Add label to board |
| `add_card_label` | `board_id`, `list_id`, `card_id`, `label_id` | Add label to card |
| `remove_card_label` | `board_id`, `list_id`, `card_id`, `label_id` | Remove label from card |

---

## Known Issues (Wekan v7.60)

- **Activity entries show the wrong name.** Wekan's web UI labels every activity entry with
  the name of whoever is viewing the board, and notification emails show "undefined". The
  activity records store the correct `userId`; only the display is wrong (upstream Wekan bug)
- **Checklist titles cannot be renamed** through this server; delete and recreate the checklist
- **WIP limits are read-only**: `get_list_wip_limit` reads them; set them in the Wekan UI

---

## Troubleshooting

**"Connection failed" errors** — verify `WEKAN_URL` is reachable from this machine:

```bash
curl -I https://wekan.example.com
```