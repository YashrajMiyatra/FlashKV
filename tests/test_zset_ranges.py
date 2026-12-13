import unittest
from flashkv.server import FlashKVServer


class TestSortedSetRanges(unittest.TestCase):
    def setUp(self):
        self.server = FlashKVServer(enable_aof=False)
        self.store = self.server.store
        self.store.zadd("ranks", {"alice": 10.0, "bob": 20.0, "carol": 30.0, "dave": 20.0})

    def test_zrevrange(self):
        # Sorted descending by score, then descending lexicographically: carol (30), dave (20), bob (20), alice (10)
        self.assertEqual(self.store.zrevrange("ranks", 0, -1), ["carol", "dave", "bob", "alice"])
        self.assertEqual(
            self.store.zrevrange("ranks", 0, 1, withscores=True),
            ["carol", 30.0, "dave", 20.0],
        )

    def test_zrangebyscore_inclusive_and_exclusive(self):
        self.assertEqual(self.store.zrangebyscore("ranks", 10, 20), ["alice", "bob", "dave"])
        self.assertEqual(self.store.zrangebyscore("ranks", "(10", "(30"), ["bob", "dave"])
        self.assertEqual(
            self.store.zrangebyscore("ranks", "-inf", "20", withscores=True),
            ["alice", 10.0, "bob", 20.0, "dave", 20.0],
        )

    def test_zcount_and_zremrangebyscore(self):
        self.assertEqual(self.store.zcount("ranks", 20, "+inf"), 3)
        self.assertEqual(self.store.zcount("ranks", "(20", "+inf"), 1)

        removed = self.store.zremrangebyscore("ranks", 10, "(30")
        self.assertEqual(removed, 3)
        self.assertEqual(self.store.zrange("ranks", 0, -1), ["carol"])

    def test_server_commands(self):
        res1 = self.server.execute_command(["ZREVRANGE", "ranks", "0", "1"])
        self.assertIn(b"carol", res1)
        self.assertIn(b"dave", res1)

        res2 = self.server.execute_command(["ZCOUNT", "ranks", "10", "20"])
        self.assertEqual(res2, b":3\r\n")

        res3 = self.server.execute_command(["ZRANGEBYSCORE", "ranks", "(20", "40", "WITHSCORES"])
        self.assertIn(b"carol", res3)
        self.assertIn(b"30.0", res3)

        res4 = self.server.execute_command(["ZREMRANGEBYSCORE", "ranks", "-inf", "20"])
        self.assertEqual(res4, b":3\r\n")


if __name__ == "__main__":
    unittest.main()
