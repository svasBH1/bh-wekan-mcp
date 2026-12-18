"""
Mocked tests for delete_card. Wekan 7.60 (v0.3.8 behavior): children are removed before the
card, and a failed DELETE reports its status instead of a bare False. Wekan 13.x (v0.4.0):
the archived card is found through the global read and deleted in one call.

Run: WEKAN_API_TOKEN=dummy python -m unittest tests.test_delete_card -v
"""
import unittest
from unittest.mock import patch, MagicMock

import requests

import server

B, L, C = "board1", "list1", "card1"
BASE = f"{server.WEKAN_URL}/api/boards/{B}/cards/{C}"
CARD_URL = f"{server.WEKAN_URL}/api/boards/{B}/lists/{L}/cards/{C}"
GLOBAL_URL = f"{server.WEKAN_URL}/api/cards/{C}"


def _not_found(url):
    response = requests.Response()
    response.status_code = 404
    response._content = b'{"error":"Card not found"}'
    response.request = requests.Request("GET", url).prepare()
    return requests.exceptions.HTTPError(response=response)


def _get_13x(card):
    def _get(session, url, **kwargs):
        if url == CARD_URL:
            raise _not_found(url)
        if url == GLOBAL_URL:
            return card
        raise AssertionError(f"unexpected GET {url}")
    return _get


def _get(session, url, **kwargs):
    if url == CARD_URL:
        return {}  # archived: Wekan's single-card GET returns nothing
    if url == f"{BASE}/checklists":
        return [{"_id": "cl1", "title": "Checklist"}]
    if url == f"{BASE}/checklists/cl1":
        return {"_id": "cl1", "items": [{"_id": "it1"}, {"_id": "it2"}]}
    if url == f"{BASE}/comments":
        return [{"_id": "cm1", "comment": "hello"}]
    raise AssertionError(f"unexpected GET {url}")


class TestDeleteCard(unittest.TestCase):

    @patch.object(server, "_build_session", return_value=MagicMock())
    @patch.object(server, "_http_delete", return_value=True)
    @patch.object(server, "_http_get", side_effect=_get)
    def test_children_deleted_before_card(self, _get_mock, delete_mock, _session):
        result = server.delete_card(B, L, C)
        urls = [call.args[1] for call in delete_mock.call_args_list]
        self.assertEqual(urls, [
            f"{BASE}/checklists/cl1/items/it1",
            f"{BASE}/checklists/cl1/items/it2",
            f"{BASE}/checklists/cl1",
            f"{BASE}/comments/cm1",
            CARD_URL,
        ])
        self.assertEqual(result, {"deleted": True, "id": C,
                                  "removed": {"checklist_items": 2, "checklists": 1, "comments": 1}})

    @patch.object(server, "_build_session", return_value=MagicMock())
    @patch.object(server, "_http_delete")
    @patch.object(server, "_http_get", return_value={"_id": C, "title": "live card"})
    def test_live_card_refused(self, _get_mock, delete_mock, _session):
        result = server.delete_card(B, L, C)
        self.assertFalse(result["deleted"])
        delete_mock.assert_not_called()

    @patch.object(server, "_build_session", return_value=MagicMock())
    @patch.object(server, "_http_get", side_effect=_get)
    def test_failed_delete_reports_status(self, _get_mock, _session):
        response = requests.Response()
        response.status_code = 500
        response._content = b'{"error":"boom"}'
        response.request = requests.Request("DELETE", CARD_URL).prepare()
        error = requests.exceptions.HTTPError(response=response)

        def _delete(session, url, **kwargs):
            if url == CARD_URL:
                raise error
            return True

        with patch.object(server, "_http_delete", side_effect=_delete):
            result = server.delete_card(B, L, C)
        self.assertFalse(result["deleted"])
        self.assertIn("HTTP 500", result["error"])
        self.assertIn("boom", result["error"])
        self.assertEqual(result["removed_before_error"], {"checklist_items": 2, "checklists": 1, "comments": 1})


class TestDeleteCard13x(unittest.TestCase):

    @patch.object(server, "_build_session", return_value=MagicMock())
    @patch.object(server, "_http_delete", return_value=True)
    def test_archived_card_deleted_in_one_call(self, delete_mock, _session):
        card = {"_id": C, "archived": True, "boardId": B, "listId": L, "revision": "7"}
        with patch.object(server, "_http_get", side_effect=_get_13x(card)):
            result = server.delete_card(B, L, C)
        self.assertTrue(result["deleted"])
        self.assertEqual([call.args[1] for call in delete_mock.call_args_list], [CARD_URL])

    @patch.object(server, "_build_session", return_value=MagicMock())
    @patch.object(server, "_http_delete")
    def test_card_on_another_board_refused(self, delete_mock, _session):
        card = {"_id": C, "archived": True, "boardId": "otherboard", "listId": L}
        with patch.object(server, "_http_get", side_effect=_get_13x(card)):
            result = server.delete_card(B, L, C)
        self.assertFalse(result["deleted"])
        self.assertIn("otherboard", result["error"])
        delete_mock.assert_not_called()

    @patch.object(server, "_build_session", return_value=MagicMock())
    @patch.object(server, "_http_delete")
    @patch.object(server, "_http_get", return_value={"_id": C, "archived": False, "revision": "3"})
    def test_live_card_refused(self, _get_mock, delete_mock, _session):
        result = server.delete_card(B, L, C)
        self.assertFalse(result["deleted"])
        delete_mock.assert_not_called()

    @patch.object(server, "_build_session", return_value=MagicMock())
    @patch.object(server, "_http_delete")
    def test_missing_card_reports_404(self, delete_mock, _session):
        def _get(session, url, **kwargs):
            raise _not_found(url)
        with patch.object(server, "_http_get", side_effect=_get):
            result = server.delete_card(B, L, C)
        self.assertFalse(result["deleted"])
        self.assertIn("HTTP 404", result["error"])
        delete_mock.assert_not_called()


class TestHttpDelete(unittest.TestCase):

    def test_raises_on_non_2xx(self):
        response = requests.Response()
        response.status_code = 500
        response.request = requests.Request("DELETE", CARD_URL).prepare()
        session = MagicMock()
        session.delete.return_value = response
        with self.assertRaises(requests.exceptions.HTTPError):
            server._http_delete(session, CARD_URL)

    def test_true_on_2xx(self):
        response = requests.Response()
        response.status_code = 200
        session = MagicMock()
        session.delete.return_value = response
        self.assertTrue(server._http_delete(session, CARD_URL))


if __name__ == "__main__":
    unittest.main()
