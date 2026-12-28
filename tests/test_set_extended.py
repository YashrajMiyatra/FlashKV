import unittest
from flashkv.server import FlashKVServer


class TestSetExtendedCommands(unittest.TestCase):
    def setUp(self):
        self.server = FlashKVServer(enable_aof=False)
        self.store = self.server.store

    def test_smismember_and_resp(self):
        self.store.sadd("tags", "python", "redis", "ml")
        self.assertEqual(self.store.smismember("tags", "python", "rust", "ml"), [1, 0, 1])
        self.assertEqual(self.store.smismember("missing", "a", "b"), [0, 0])

        resp = self.server.execute_command(["SMISMEMBER", "tags", "redis", "go"])
        self.assertEqual(resp, b"*2\r\n:1\r\n:0\r\n")

        self.store.set("strkey", "val")
        err = self.server.execute_command(["SMISMEMBER", "strkey", "a"])
        self.assertTrue(err.startswith(b"-ERR WRONGTYPE"))

    def test_sintercard_with_and_without_limit(self):
        self.store.sadd("s1", "a", "b", "c", "d")
        self.store.sadd("s2", "b", "c", "d", "e")
        self.assertEqual(self.store.sintercard("s1", "s2"), 3)
        self.assertEqual(self.store.sintercard("s1", "s2", limit=2), 2)

        resp = self.server.execute_command(["SINTERCARD", "2", "s1", "s2", "LIMIT", "2"])
        self.assertEqual(resp, b":2\r\n")

        bad = self.server.execute_command(["SINTERCARD", "2", "s1", "s2", "LIMIT", "-1"])
        self.assertTrue(bad.startswith(b"-ERR"))


if __name__ == "__main__":
    unittest.main()
