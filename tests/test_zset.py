import unittest
from flashkv.server import FlashKVServer


class TestSortedSets(unittest.TestCase):
    def setUp(self):
        self.server = FlashKVServer(enable_aof=False)
        self.store = self.server.store

    def test_zadd_zscore_zcard(self):
        added = self.store.zadd("leaderboard", {"alice": 100.0, "bob": 250.5, "charlie": 175.0})
        self.assertEqual(added, 3)
        self.assertEqual(self.store.zcard("leaderboard"), 3)
        self.assertEqual(self.store.zscore("leaderboard", "bob"), 250.5)
        self.assertIsNone(self.store.zscore("leaderboard", "unknown"))

        # Updating existing member returns 0 newly added
        added2 = self.store.zadd("leaderboard", {"alice": 300.0})
        self.assertEqual(added2, 0)
        self.assertEqual(self.store.zscore("leaderboard", "alice"), 300.0)

    def test_zrange_and_zrank(self):
        self.store.zadd("scores", {"b": 20.0, "a": 10.0, "c": 20.0, "d": 5.0})
        # Order: d (5), a (10), b (20), c (20) - lexicographical tie-break
        self.assertEqual(self.store.zrange("scores", 0, -1), ["d", "a", "b", "c"])
        self.assertEqual(self.store.zrange("scores", 1, 2), ["a", "b"])
        self.assertEqual(
            self.store.zrange("scores", 0, 1, withscores=True),
            ["d", 5.0, "a", 10.0],
        )
        self.assertEqual(self.store.zrank("scores", "d"), 0)
        self.assertEqual(self.store.zrank("scores", "b"), 2)
        self.assertEqual(self.store.zrank("scores", "c"), 3)
        self.assertIsNone(self.store.zrank("scores", "missing"))

    def test_zincrby_and_zrem(self):
        self.store.zadd("board", {"p1": 10.0, "p2": 20.0})
        new_score = self.store.zincrby("board", 15.0, "p1")
        self.assertEqual(new_score, 25.0)
        self.assertEqual(self.store.zrank("board", "p1"), 1)

        removed = self.store.zrem("board", "p2", "nonexistent")
        self.assertEqual(removed, 1)
        self.assertEqual(self.store.zcard("board"), 1)

    def test_wrongtype_error(self):
        self.store.set("plain", "value")
        with self.assertRaises(TypeError):
            self.store.zadd("plain", {"a": 1.0})
        with self.assertRaises(TypeError):
            self.store.zrange("plain", 0, -1)

    def test_server_resp_commands(self):
        res1 = self.server.execute_command(["ZADD", "rank", "10", "u1", "5", "u2"])
        self.assertEqual(res1, b":2\r\n")
        res2 = self.server.execute_command(["ZRANGE", "rank", "0", "-1", "WITHSCORES"])
        self.assertIn(b"u2", res2)
        self.assertIn(b"5.0", res2)
        res3 = self.server.execute_command(["ZRANK", "rank", "u1"])
        self.assertEqual(res3, b":1\r\n")


if __name__ == "__main__":
    unittest.main()
