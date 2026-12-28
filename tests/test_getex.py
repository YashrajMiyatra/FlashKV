import time
import unittest
from flashkv.server import FlashKVServer


class TestGetExCommand(unittest.TestCase):
    def setUp(self):
        self.server = FlashKVServer(enable_aof=False)
        self.store = self.server.store

    def test_getex_ttl_modes_and_persist(self):
        self.store.set("token", "abc123")
        self.assertEqual(self.store.getex("token", ex=30), "abc123")
        self.assertGreater(self.store.ttl("token"), 0)

        self.assertEqual(self.store.getex("token", persist=True), "abc123")
        self.assertEqual(self.store.ttl("token"), -1)

        future_ms = int((time.time() + 15) * 1000)
        self.assertEqual(self.store.getex("token", pxat=future_ms), "abc123")
        self.assertGreater(self.store.pttl("token"), 0)
        self.assertIsNone(self.store.getex("missing", ex=10))

    def test_getex_server_resp_and_guards(self):
        self.server.execute_command(["SET", "session", "xyz"])
        resp = self.server.execute_command(["GETEX", "session", "PX", "5000"])
        self.assertEqual(resp, b"$3\r\nxyz\r\n")
        self.assertGreater(self.store.pttl("session"), 0)

        self.assertEqual(self.server.execute_command(["GETEX", "session", "PERSIST"]), b"$3\r\nxyz\r\n")
        self.assertEqual(self.store.ttl("session"), -1)

        err_syntax = self.server.execute_command(["GETEX", "session", "EX", "10", "PERSIST"])
        self.assertTrue(err_syntax.startswith(b"-ERR"))

        self.store.rpush("items", "1")
        err_wrongtype = self.server.execute_command(["GETEX", "items", "EX", "10"])
        self.assertTrue(err_wrongtype.startswith(b"-ERR WRONGTYPE"))


if __name__ == "__main__":
    unittest.main()
