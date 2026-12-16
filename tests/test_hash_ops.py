import unittest
from flashkv.server import FlashKVServer


class TestHashFieldOps(unittest.TestCase):
    def setUp(self):
        self.server = FlashKVServer(enable_aof=False)
        self.store = self.server.store

    def test_hmget_hsetnx_hstrlen(self):
        self.assertEqual(self.store.hsetnx("user:1", "name", "Yashraj"), 1)
        self.assertEqual(self.store.hsetnx("user:1", "name", "Other"), 0)
        self.store.hset("user:1", {"role": "engineer"})

        self.assertEqual(
            self.store.hmget("user:1", "name", "role", "missing"),
            ["Yashraj", "engineer", None],
        )
        self.assertEqual(self.store.hstrlen("user:1", "name"), 7)
        self.assertEqual(self.store.hstrlen("user:1", "missing"), 0)
        self.assertEqual(self.store.hmget("missing_key", "a", "b"), [None, None])

    def test_wrongtype_guards(self):
        self.store.set("plain", "abc")
        with self.assertRaises(TypeError):
            self.store.hmget("plain", "f")
        with self.assertRaises(TypeError):
            self.store.hsetnx("plain", "f", "v")
        with self.assertRaises(TypeError):
            self.store.hstrlen("plain", "f")

    def test_server_resp_commands(self):
        self.assertEqual(self.server.execute_command(["HSETNX", "h1", "k1", "hello"]), b":1\r\n")
        self.assertEqual(self.server.execute_command(["HSETNX", "h1", "k1", "world"]), b":0\r\n")
        self.assertEqual(self.server.execute_command(["HSTRLEN", "h1", "k1"]), b":5\r\n")
        res = self.server.execute_command(["HMGET", "h1", "k1", "k2"])
        self.assertIn(b"$5\r\nhello\r\n", res)
        self.assertIn(b"$-1\r\n", res)


if __name__ == "__main__":
    unittest.main()
