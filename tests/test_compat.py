"""
Mocked tests for the v0.4.0 version-dependent tools: get_board_users, the board-member
check on set_card_members / set_card_assignees, move_card positions and create_list.
Each runs against a Wekan 7.60 answer shape and a Wekan 13.x one.

Run: WEKAN_API_TOKEN=dummy python -m unittest tests.test_compat -v
"""
import unittest
from unittest.mock import patch

import server
from tests.test_revisions import Server, _resp

B, L, L2, C = "board1", "list1", "list2", "card1"
W = server.WEKAN_URL
BOARD_URL = f"{W}/api/boards/{B}"
MEMBERS_URL = f"{W}/api/boards/{B}/members"
CARD_URL = f"{W}/api/boards/{B}/lists/{L}/cards/{C}"
CARD2_URL = f"{W}/api/boards/{B}/lists/{L2}/cards/{C}"
BOARD = {"_id": B, "members": [
    {"userId": "u1", "isAdmin": True, "isActive": True},
    {"userId": "u2", "isAdmin": False, "isActive": True, "isWorker": True},
]}


def run(fake, fn, *args):
    with patch.object(server, "_build_session", return_value=fake.session):
        return fn(*args)


class TestGetBoardUsers(unittest.TestCase):

    def test_13x_members_route(self):
        fake = Server({MEMBERS_URL: _resp(200, [
            {"userId": "u1", "username": "ann", "fullname": "Ann A", "isActive": True, "role": "board-admin"},
            {"userId": "u2", "username": "bob", "fullname": None, "isActive": True, "role": "worker"},
        ], url=MEMBERS_URL)}, [])
        result = run(fake, server.get_board_users, B)
        self.assertEqual(result, [
            {"id": "u1", "username": "ann", "fullname": "Ann A", "isAdmin": True, "isActive": True, "isWorker": False},
            {"id": "u2", "username": "bob", "fullname": "", "isAdmin": False, "isActive": True, "isWorker": True},
        ])
        self.assertEqual(fake.get_urls, [MEMBERS_URL])

    def _760(self, members_answer):
        fake = Server({MEMBERS_URL: members_answer,
                       BOARD_URL: _resp(200, BOARD, url=BOARD_URL),
                       f"{W}/api/users/u1": _resp(200, {"_id": "u1", "username": "ann"}),
                       f"{W}/api/users/u2": _resp(200, {"_id": "u2", "username": "bob"})}, [])
        return fake, run(fake, server.get_board_users, B)

    def test_760_fallback_on_404(self):
        fake, result = self._760(_resp(404, {"error": "Not found"}, url=MEMBERS_URL))
        self.assertEqual([(u["id"], u["username"], u["isAdmin"], u["isWorker"]) for u in result],
                         [("u1", "ann", True, False), ("u2", "bob", False, True)])
        self.assertEqual(fake.get_urls[:2], [MEMBERS_URL, BOARD_URL])

    def test_760_fallback_on_405(self):
        _, result = self._760(_resp(405, url=MEMBERS_URL))
        self.assertEqual(len(result), 2)

    def test_760_fallback_on_html(self):
        page = _resp(200, url=MEMBERS_URL)
        page._content = b"<!DOCTYPE html><html></html>"
        _, result = self._760(page)
        self.assertEqual(len(result), 2)

    def test_403_is_an_error(self):
        fake = Server({MEMBERS_URL: _resp(403, {"error": "Forbidden"}, url=MEMBERS_URL)}, [])
        result = run(fake, server.get_board_users, B)
        self.assertEqual(result, [{"error": "HTTP 403: Forbidden"}])


class TestMemberGuard(unittest.TestCase):

    def test_stranger_refused_without_a_write(self):
        for fn, ids in ((server.set_card_members, ["u1", "stranger1"]), (server.set_card_assignees, ["stranger1"])):
            fake = Server({BOARD_URL: _resp(200, BOARD, url=BOARD_URL)}, [])
            result = run(fake, fn, B, L, C, ids)
            self.assertIn("stranger1", result["error"])
            self.assertEqual(fake.write_calls, [])

    def test_members_written_13x(self):
        fake = Server({BOARD_URL: _resp(200, BOARD, url=BOARD_URL),
                       CARD_URL: _resp(200, {"_id": C, "revision": "4"})},
                      [_resp(200, {"_id": C}, "PUT")])
        result = run(fake, server.set_card_members, B, L, C, ["u1", "u2"])
        self.assertEqual(result, {"id": C, "members": ["u1", "u2"]})
        self.assertEqual(fake.write_calls[0][2]["If-Match"], '"4"')

    def test_assignee_written_760(self):
        fake = Server({BOARD_URL: _resp(200, BOARD, url=BOARD_URL),
                       CARD_URL: _resp(200, {"_id": C})},
                      [_resp(200, {"_id": C, "assignees": ["u2"]}, "PUT")])
        result = run(fake, server.set_card_assignees, B, L, C, ["u2"])
        self.assertEqual(result, {"id": C, "assignees": ["u2"]})
        self.assertNotIn("If-Match", fake.write_calls[0][2])

    def test_empty_list_skips_the_board_read(self):
        fake = Server({CARD_URL: _resp(200, {"_id": C})}, [_resp(200, {"_id": C}, "PUT")])
        result = run(fake, server.set_card_assignees, B, L, C, [])
        self.assertEqual(result["id"], C)
        self.assertNotIn(BOARD_URL, fake.get_urls)


class TestMoveCard(unittest.TestCase):

    def test_13x_bottom_gets_a_second_write(self):
        fake = Server({CARD_URL: _resp(200, {"_id": C, "revision": "1"}),
                       CARD2_URL: [_resp(200, {"_id": C, "listId": L2, "sort": -5, "revision": "2"}),
                                   _resp(200, {"_id": C, "title": "T", "listId": L2, "sort": 999999, "revision": "3"})]},
                      [_resp(200, {"_id": C}, "PUT"), _resp(200, {"_id": C}, "PUT")])
        result = run(fake, server.move_card, B, L, L2, C, "bottom")
        self.assertEqual(result, {"id": C, "title": "T", "listId": L2, "sort": 999999})
        self.assertEqual([(c[1], c[3]) for c in fake.write_calls],
                         [(CARD_URL, {"listId": L2, "sort": 999999}), (CARD2_URL, {"sort": 999999})])
        self.assertEqual(fake.write_calls[1][2]["If-Match"], '"2"')

    def test_760_bottom_is_one_write(self):
        fake = Server({CARD_URL: _resp(200, {"_id": C}),
                       CARD2_URL: _resp(200, {"_id": C, "title": "T", "listId": L2, "sort": 999999})},
                      [_resp(200, {"_id": C}, "PUT")])
        result = run(fake, server.move_card, B, L, L2, C, "bottom")
        self.assertEqual(result["sort"], 999999)
        self.assertEqual(len(fake.write_calls), 1)

    def test_top_is_one_write(self):
        fake = Server({CARD_URL: _resp(200, {"_id": C, "revision": "1"}),
                       CARD2_URL: _resp(200, {"_id": C, "title": "T", "listId": L2, "sort": -3, "revision": "2"})},
                      [_resp(200, {"_id": C}, "PUT")])
        result = run(fake, server.move_card, B, L, L2, C, "top")
        self.assertEqual(result["listId"], L2)
        self.assertEqual(len(fake.write_calls), 1)


class TestCreateList(unittest.TestCase):

    def test_sends_empty_swimlane(self):
        fake = Server({}, [_resp(200, {"_id": "newlist"}, "POST")])
        result = run(fake, server.create_list, B, "Smoke list")
        self.assertEqual(result["id"], "newlist")
        _, url, _, body = fake.write_calls[0]
        self.assertEqual((url, body), (f"{W}/api/boards/{B}/lists", {"title": "Smoke list", "swimlaneId": ""}))


class TestEditBoardLabelRemoved(unittest.TestCase):

    def test_tool_is_gone(self):
        self.assertFalse(hasattr(server, "edit_board_label"))


if __name__ == "__main__":
    unittest.main()
