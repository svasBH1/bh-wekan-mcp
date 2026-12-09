"""
Unit tests for the LDAP (DDP) login in setup_wekan.py.

Run: python -m pytest tests/ -v
Or:  python -m unittest discover tests -v

No network access: a fake websocket replays the DDP exchange.
"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import setup_wekan  # noqa: E402


class FakeSocket:
    """Replays scripted server messages and records what the client sends."""

    def __init__(self, replies):
        self.replies = [json.dumps(r) for r in replies]
        self.sent = []
        self.closed = False

    def send(self, data):
        self.sent.append(json.loads(data))

    def recv(self):
        return self.replies.pop(0)

    def close(self):
        self.closed = True


class FakeWebsocketModule:
    def __init__(self, sock):
        self.sock = sock
        self.url = None

    def create_connection(self, url, timeout=None):
        self.url = url
        return self.sock


class TestLdapLogin(unittest.TestCase):
    def _run(self, replies):
        sock = FakeSocket(replies)
        fake = FakeWebsocketModule(sock)
        original = setup_wekan.websocket
        setup_wekan.websocket = fake
        try:
            result = setup_wekan.login_ldap("https://wekan.example.com/", "alice", "secret")
        finally:
            setup_wekan.websocket = original
        return result, sock, fake

    def test_success_returns_token_user_and_expiry(self):
        result, sock, fake = self._run([
            {"server_id": "0"},
            {"msg": "connected", "session": "abc"},
            {"msg": "ping", "id": "p1"},
            {"msg": "result", "id": "1",
             "result": {"id": "USERID", "token": "TOKEN", "tokenExpires": {"$date": 1798761600000}}},
        ])
        self.assertEqual(result[0], "TOKEN")
        self.assertEqual(result[1], "USERID")
        self.assertEqual(result[2], "2027-01-01 00:00 UTC")
        self.assertEqual(fake.url, "wss://wekan.example.com/websocket")
        self.assertEqual(sock.sent[0]["msg"], "connect")
        login = sock.sent[1]
        self.assertEqual(login["method"], "login")
        self.assertEqual(login["params"][0],
                         {"ldap": True, "username": "alice", "ldapPass": "secret", "ldapOptions": {}})
        self.assertEqual(sock.sent[2], {"msg": "pong", "id": "p1"})
        self.assertTrue(sock.closed)

    def test_failed_login_returns_nothing(self):
        result, sock, _ = self._run([
            {"msg": "connected", "session": "abc"},
            {"msg": "result", "id": "1", "error": {"error": 403, "reason": "User or password incorrect"}},
        ])
        self.assertEqual(result, (None, None, None))
        self.assertTrue(sock.closed)

    def test_ddp_url_mapping(self):
        self.assertEqual(setup_wekan._ddp_url("http://host:3000"), "ws://host:3000/websocket")
        with self.assertRaises(ValueError):
            setup_wekan._ddp_url("wekan.example.com")


if __name__ == "__main__":
    unittest.main()
