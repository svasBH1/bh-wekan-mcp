"""
Live smoke test: calls every MCP tool against a real Wekan server and reports each one.

Not collected by `python -m unittest discover tests` (the file name does not start with
test_). It reads WEKAN_URL, WEKAN_API_TOKEN and WEKAN_USER_ID from the .env file given
with --env, which wins over the environment and any .env in the working directory.

  venv/bin/python tests/live_smoke.py --env /path/to/server.env --board BOARD_ID
  venv/bin/python tests/live_smoke.py --env /path/to/server.env --board BOARD_ID --write

Without --write, only read tools run, on the board's lists, its first card and that
card's checklists and comments.

--write also runs the write tools on a throwaway card ("MCP smoke test <time>") in the
board's first list, and archives and deletes that card at the end. It leaves one list
and one label named "MCP smoke test <time>" on the board (there is no tool to delete
either). Use --write only on a test board or a copy of production.

A result fails when it is empty where data is expected, carries an "error" key, or
mentions Unauthorized (Wekan can answer 200 with Unauthorized in the body).
Exit code: 0 when every tool that ran passed, 1 otherwise.
"""
import argparse
import os
import re
import sys
import time

from dotenv import load_dotenv

RESULTS = []  # (tool, status, detail)


def _bad(result, expect_data=True):
    if result is None:
        return "no result"
    text = str(result)
    if "Unauthorized" in text:
        return "Unauthorized in the response"
    if isinstance(result, dict) and "error" in result:
        return f"error: {result['error']}"
    if isinstance(result, list):
        errors = [r for r in result if isinstance(r, dict) and "error" in r]
        if errors:
            return f"error: {errors[0]['error']}"
        if expect_data and not result:
            return "empty list"
    if isinstance(result, str) and result.startswith(("HTTP error", "Connection failed")):
        return result
    return ""


def check(tool, func, *args, expect_data=True, **kwargs):
    """Call one tool, record PASS or FAIL, and return its result (None on an exception)."""
    try:
        result = func(*args, **kwargs)
    except Exception as e:  # a tool should return an error dict, never raise
        RESULTS.append((tool, "FAIL", f"raised {type(e).__name__}: {e}"))
        return None
    problem = _bad(result, expect_data)
    RESULTS.append((tool, "FAIL" if problem else "PASS", problem))
    return None if problem else result


def skip(tool, reason):
    RESULTS.append((tool, "SKIP", reason))


def _id(result):
    if isinstance(result, list):
        result = result[0] if result else {}
    if isinstance(result, dict):
        return result.get("id") or result.get("_id") or ""
    return ""


def read_checks(s, board):
    check("get_mcp_version", s.get_mcp_version)
    check("get_wekan_version", s.get_wekan_version)
    check("test_connection", s.test_connection)
    check("get_allowed_colors", s.get_allowed_colors)
    check("list_boards", s.list_boards)
    check("get_board", s.get_board, board)
    lists = check("get_lists", s.get_lists, board) or []
    check("get_board_labels", s.get_board_labels, board, expect_data=False)
    check("get_board_users", s.get_board_users, board)
    check("get_custom_fields", s.get_custom_fields, board, expect_data=False)
    if not lists:
        return None, None
    check("get_list_wip_limit", s.get_list_wip_limit, board, _id(lists))

    card, card_list = None, None
    for lst in lists:
        cards = s.get_cards(board, _id(lst))
        if isinstance(cards, list) and cards and not _bad(cards):
            card, card_list = cards[0], _id(lst)
            break
    if not card:
        skip("get_cards", "no list on this board has a card")
        return _id(lists), None
    RESULTS.append(("get_cards", "PASS", ""))
    cid = _id(card)
    got = check("get_card", s.get_card, board, card_list, cid)
    check("get_card_color", s.get_card_color, board, card_list, cid)
    check("get_card_due_date", s.get_card_due_date, board, card_list, cid)
    check("get_card_members", s.get_card_members, board, card_list, cid)
    check("get_card_assignees", s.get_card_assignees, board, card_list, cid)
    check("get_checklists", s.get_checklists, board, cid, expect_data=False)
    check("get_comments", s.get_comments, board, cid, expect_data=False)
    title = (got or {}).get("title") or ""
    words = [w for w in title.split() if len(w) > 3]
    if words:
        check("search_cards", s.search_cards, board, words[0])
    else:
        skip("search_cards", "first card's title has no word to search for")
    return _id(lists), card_list


def write_checks(s, board, list_id):
    stamp = time.strftime("%Y%m%d-%H%M%S")
    name = f"MCP smoke test {stamp}"
    card = check("add_card", s.add_card, board, list_id, name,
                 "Created by tests/live_smoke.py; deleted at the end of the run.")
    cid = _id(card)
    if not cid:
        return
    check("update_card", s.update_card, board, list_id, cid, description="Updated by the smoke test.")
    check("set_card_color", s.set_card_color, board, list_id, cid, "silver")
    color = s.get_card_color(board, list_id, cid)
    if "silver" not in str(color):
        RESULTS.append(("set_card_color", "FAIL", f"read back {color}"))
    check("set_card_due_date", s.set_card_due_date, board, list_id, cid, "2030-01-01T17:00:00.000Z")
    check("set_card_due_date (clear)", s.set_card_due_date, board, list_id, cid, "", expect_data=False)
    members = s.get_card_members(board, list_id, cid)
    current = members.get("members", []) if isinstance(members, dict) else []
    check("set_card_members", s.set_card_members, board, list_id, cid, current, expect_data=False)
    check("set_card_assignees", s.set_card_assignees, board, list_id, cid, [], expect_data=False)

    checklist = check("add_checklist", s.add_checklist, board, cid, "Smoke checklist")
    clid = _id(checklist)
    if clid:
        item = check("add_checklist_item", s.add_checklist_item, board, cid, clid, "one")
        check("add_checklist_items", s.add_checklist_items, board, cid, clid, ["two", "three"])
        iid = _id(item)
        if iid:
            check("get_checklist_item", s.get_checklist_item, board, cid, clid, iid)
            check("update_checklist_item", s.update_checklist_item, board, cid, clid, iid, is_finished=True)
            check("delete_checklist_item", s.delete_checklist_item, board, cid, clid, iid)
        check("delete_checklist", s.delete_checklist, board, cid, clid)

    comment = check("add_comment", s.add_comment, board, cid, "Smoke test comment")
    if _id(comment):
        check("get_comment", s.get_comment, board, cid, _id(comment))

    label = check("add_board_label", s.add_board_label, board, name, "silver")
    lid = _id(label)
    if lid:
        check("edit_board_label", s.edit_board_label, board, lid, color="gray")
        check("add_card_label", s.add_card_label, board, list_id, cid, lid)
        check("remove_card_label", s.remove_card_label, board, list_id, cid, lid)

    fields = s.get_custom_fields(board)
    if isinstance(fields, list) and fields and not _bad(fields):
        check("set_custom_field", s.set_custom_field, board, list_id, cid, _id(fields), "smoke")
    else:
        skip("set_custom_field", "board has no custom fields")

    found = s.search_cards(board, stamp)
    if cid not in str(found):
        RESULTS.append(("search_cards (new card)", "FAIL", "the new card was not found"))

    new_list = check("create_list", s.create_list, board, name)
    current_list = list_id
    if _id(new_list):
        if check("move_card", s.move_card, board, list_id, _id(new_list), cid):
            current_list = _id(new_list)

    check("archive_card", s.archive_card, board, current_list, cid)
    check("restore_card", s.restore_card, board, current_list, cid)
    s.archive_card(board, current_list, cid)
    check("delete_card", s.delete_card, board, current_list, cid)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--env", required=True, help=".env file with WEKAN_URL, WEKAN_API_TOKEN, WEKAN_USER_ID")
    parser.add_argument("--board", required=True, help="board ID to test on")
    parser.add_argument("--write", action="store_true", help="also run the write tools (test boards only)")
    args = parser.parse_args()

    if not os.path.isfile(args.env):
        sys.exit(f"{args.env}: not found")
    load_dotenv(args.env, override=True)
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import server as s

    print(f"bh-wekan-mcp {s.__version__} against {s.WEKAN_URL}, board {args.board}"
          f"{' (with writes)' if args.write else ''}")
    first_list, _ = read_checks(s, args.board)
    if args.write:
        if first_list:
            write_checks(s, args.board, first_list)
        else:
            skip("write tools", "board has no list")

    width = max(len(t) for t, _, _ in RESULTS)
    for tool, status, detail in RESULTS:
        print(f"{status:4}  {tool:<{width}}  {detail}")
    failed = [t for t, st, _ in RESULTS if st == "FAIL"]
    ran = {t.split(" ")[0] for t, st, _ in RESULTS if st != "SKIP"}
    source = open(s.__file__, encoding="utf-8").read()
    tools = re.findall(r"@mcp\.tool\(\)\s*\ndef (\w+)", source)
    not_run = [t for t in tools if t not in ran]
    print(f"\n{len(RESULTS) - len(failed)} passed or skipped, {len(failed)} failed")
    if not_run:
        print("Tools not run: " + ", ".join(not_run))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
