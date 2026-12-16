import unittest
from flashkv.server import FlashKVServer


class TestListMutationOps(unittest.TestCase):
    def setUp(self):
        self.server = FlashKVServer(enable_aof=False)
        self.store = self.server.store

    def test_ltrim_and_lset(self):
        self.store.rpush("mylist", "a", "b", "c", "d", "e")
        self.assertTrue(self.store.ltrim("mylist", 1, -2))
        self.assertEqual(self.store.lrange("mylist", 0, -1), ["b", "c", "d"])

        self.assertTrue(self.store.lset("mylist", -1, "Z"))
        self.assertEqual(self.store.lrange("mylist", 0, -1), ["b", "c", "Z"])

        # Empty slice removes key
        self.assertTrue(self.store.ltrim("mylist", 5, 10))
        self.assertEqual(self.store.llen("mylist"), 0)

    def test_lrem_head_tail_all(self):
        self.store.rpush("items", "a", "b", "a", "c", "a", "d")
        self.assertEqual(self.store.lrem("items", 1, "a"), 1)
        self.assertEqual(self.store.lrange("items", 0, -1), ["b", "a", "c", "a", "d"])

        self.assertEqual(self.store.lrem("items", -1, "a"), 1)
        self.assertEqual(self.store.lrange("items", 0, -1), ["b", "a", "c", "d"])

        self.assertEqual(self.store.lrem("items", 0, "a"), 1)
        self.assertEqual(self.store.lrange("items", 0, -1), ["b", "c", "d"])

    def test_errors_and_resp_commands(self):
        self.store.set("str", "hello")
        with self.assertRaises(TypeError):
            self.store.ltrim("str", 0, 1)
        with self.assertRaises(ValueError):
            self.store.lset("missing", 0, "x")

        self.server.execute_command(["RPUSH", "rk", "x", "y", "x", "z"])
        self.assertEqual(self.server.execute_command(["LSET", "rk", "1", "Y"]), b"+OK\r\n")
        self.assertEqual(self.server.execute_command(["LREM", "rk", "0", "x"]), b":2\r\n")
        self.assertEqual(self.server.execute_command(["LTRIM", "rk", "0", "0"]), b"+OK\r\n")
        self.assertEqual(self.store.lrange("rk", 0, -1), ["Y"])


if __name__ == "__main__":
    unittest.main()
