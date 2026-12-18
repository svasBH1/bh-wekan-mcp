"""
Mocked tests for card writes across Wekan versions (v0.4.0).

Wekan 13.x card reads carry a "revision" and card writes need If-Match: "<revision>";
Wekan 7.60 reads carry none and the header is not sent. The session is mocked with
real requests.Response objects so raise_for_status behaves as it does live.

Run: WEKAN_API_TOKEN=dummy python -m unittest tests.test_revisions -v
"""
import json
import unittest
from unittest.mock import patch, MagicMock

import requests

import server

B, L, C = "board1", "list1", "card1"
CARD_URL = f"{server.WEKAN_URL}/api/boards/{B}/lists/{L}/cards/{C}"
GLOBAL_URL = f"{server.WEKAN_URL}/api/cards/{C}"


def _resp(status, body=None, method="GET", url=CARD_URL):
    r = requests.Response()
    r.status_code = status
    r._content = b"" if body is None else json.dumps(body).encode()
    r.request = requests.Request(method, url).prepare()
    return r


class Server:
    """A fake Wekan: GET answers come from `gets` by URL, PUT/POST answers in order."""

    def __init__(self, gets, writes):
        self.gets = gets
        self.writes = list(writes)
        self.session = MagicMock()
        self.session.get.side_effect = self._get
        self.session.put.side_effect = self._write("PUT")
        self.session.post.side_effect = self._write("POST")
        self.get_urls = []
        self.write_calls = []

    def _get(self, url, headers=None, **kwargs):
        self.get_urls.append(url)
        answer = self.gets[url]
        if isinstance(answer, list):
            answer = answer.pop(0)
        return answer

    def _write(self, method):
        def send(url, headers=None, json=None, **kwargs):
            self.write_calls.append((method, url, dict(headers or {}), json))
            return self.writes.pop(0)
        return send


class TestCardWriteRevision(unittest.TestCase):

    def _run(self, fake, fn, *args):
        with patch.object(server, "_build_session", return_value=fake.session):
            return fn(*args)

    def test_13x_sends_if_match_from_the_read(self):
        fake = Server({CARD_URL: _resp(200, {"_id": C, "revision": "123"})},
                      [_resp(200, {"_id": C}, "PUT")])
        result = self._run(fake, server.set_card_color, B, L, C, "red")
        self.assertEqual(result["id"], C)
        method, url, headers, body = fake.write_calls[0]
        self.assertEqual((method, url, body), ("PUT", CARD_URL, {"color": "red"}))
        self.assertEqual(headers["If-Match"], '"123"')

    def test_760_sends_no_if_match(self):
        fake = Server({CARD_URL: _resp(200, {"_id": C, "color": "blue"})},
                      [_resp(200, {"_id": C, "color": "red"}, "PUT")])
        result = self._run(fake, server.set_card_color, B, L, C, "red")
        self.assertEqual(result, {"id": C, "color": "red"})
        self.assertNotIn("If-Match", fake.write_calls[0][2])

    def test_412_reads_again_and_retries_once(self):
        fake = Server({CARD_URL: [_resp(200, {"_id": C, "revision": "1"}),
                                  _resp(200, {"_id": C, "revision": "2"})]},
                      [_resp(412, {"error": "Revision no longer matches"}, "PUT"),
                       _resp(200, {"_id": C}, "PUT")])
        result = self._run(fake, server.set_card_due_date, B, L, C, "2030-01-01T17:00:00.000Z")
        self.assertEqual(result["id"], C)
        self.assertEqual([c[2]["If-Match"] for c in fake.write_calls], ['"1"', '"2"'])

    def test_second_412_is_an_error(self):
        fake = Server({CARD_URL: [_resp(200, {"_id": C, "revision": "1"}),
                                  _resp(200, {"_id": C, "revision": "2"})]},
                      [_resp(412, {"error": "Revision no longer matches"}, "PUT"),
                       _resp(412, {"error": "Revision no longer matches"}, "PUT")])
        result = self._run(fake, server.update_card, B, L, C, "New title")
        self.assertEqual(result["error"], "HTTP 412: Revision no longer matches")
        self.assertEqual(len(fake.write_calls), 2)

    def test_13x_restore_reads_archived_card_globally(self):
        fake = Server({CARD_URL: _resp(404, {"error": "Card not found"}),
                       GLOBAL_URL: _resp(200, {"_id": C, "archived": True, "revision": "9"}, url=GLOBAL_URL)},
                      [_resp(200, {"_id": C}, "PUT")])
        result = self._run(fake, server.restore_card, B, L, C)
        self.assertEqual(result, {"id": C, "archived": False})
        self.assertEqual(fake.get_urls, [CARD_URL, GLOBAL_URL])
        _, url, headers, body = fake.write_calls[0]
        self.assertEqual((url, body, headers["If-Match"]), (CARD_URL, {"archive": "false"}, '"9"'))

    def test_760_restore_never_calls_the_global_route(self):
        fake = Server({CARD_URL: _resp(200)}, [_resp(200, {"_id": C}, "PUT")])
        result = self._run(fake, server.restore_card, B, L, C)
        self.assertEqual(result, {"id": C, "archived": False})
        self.assertEqual(fake.get_urls, [CARD_URL])
        self.assertNotIn("If-Match", fake.write_calls[0][2])

    def test_missing_card_on_13x_is_an_error(self):
        fake = Server({CARD_URL: _resp(404, {"error": "Card not found"}),
                       GLOBAL_URL: _resp(404, {"error": "Card not found"}, url=GLOBAL_URL)}, [])
        result = self._run(fake, server.archive_card, B, L, C)
        self.assertEqual(result["error"], "HTTP 404: Card not found")
        self.assertEqual(fake.write_calls, [])

    def test_custom_field_posts_with_if_match(self):
        fake = Server({CARD_URL: _resp(200, {"_id": C, "revision": "5"})},
                      [_resp(200, {"_id": C}, "POST")])
        result = self._run(fake, server.set_custom_field, B, L, C, "cf1", "high")
        self.assertEqual(result, {"fieldId": "cf1", "value": "high"})
        method, url, headers, _ = fake.write_calls[0]
        self.assertEqual((method, url, headers["If-Match"]), ("POST", f"{CARD_URL}/customFields/cf1", '"5"'))

    def test_custom_field_not_on_card(self):
        fake = Server({CARD_URL: _resp(200, {"_id": C, "revision": "5"})},
                      [_resp(409, {"error": "Custom field is not on this card"}, "POST")])
        result = self._run(fake, server.set_custom_field, B, L, C, "cf1", "high")
        self.assertIn("not on this card", result["error"])

    def test_label_retry_rebuilds_from_the_fresh_card(self):
        fake = Server({CARD_URL: [_resp(200, {"_id": C, "labelIds": ["a"], "revision": "1"}),
                                  _resp(200, {"_id": C, "labelIds": ["a", "b"], "revision": "2"})]},
                      [_resp(412, {"error": "Revision no longer matches"}, "PUT"),
                       _resp(200, {"_id": C}, "PUT")])
        result = self._run(fake, server.add_card_label, B, L, C, "c")
        self.assertEqual([c[3] for c in fake.write_calls], [{"labelIds": ["a", "c"]}, {"labelIds": ["a", "b", "c"]}])
        self.assertEqual(result, {"id": C, "labelIds": ["a", "b", "c"]})


class TestHttpError(unittest.TestCase):

    def test_reason_from_error_body(self):
        e = requests.exceptions.HTTPError(response=_resp(403, {"error": "Forbidden"}))
        self.assertEqual(server._http_error(e), "HTTP 403: Forbidden")

    def test_status_only_without_json(self):
        r = _resp(502)
        r._content = b"<html>Bad Gateway</html>"
        self.assertEqual(server._http_error(requests.exceptions.HTTPError(response=r)), "HTTP 502")


if __name__ == "__main__":
    unittest.main()
