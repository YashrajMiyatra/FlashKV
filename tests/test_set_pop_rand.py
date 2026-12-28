import unittest
from flashkv.server import FlashKVServer


class TestSetPopAndRandMember(unittest.TestCase):
    def setUp(self):
        self.server = FlashKVServer(enable_aof=False)
        self.store = self.server.store

    def test_srandmember_single_positive_negative_and_missing(self):
        self.store.sadd("bag", "a", "b", "c")
        single = self.store.srandmember("bag")
        self.assertIn(single, {"a", "b", "c"})
        self.assertEqual(self.store.scard("bag"), 3)

        distinct = self.store.srandmember("bag", count=2)
        self.assertEqual(len(distinct), 2)
        self.assertEqual(len(set(distinct)), 2)

        with_replacement = self.store.srandmember("bag", count=-5)
        self.assertEqual(len(with_replacement), 5)

        self.assertIsNone(self.store.srandmember("missing"))
        self.assertEqual(self.store.srandmember("missing", count=2), [])

    def test_spop_removes_elements_and_resp(self):
        self.store.sadd("queue", "x", "y", "z")
        one = self.store.spop("queue")
        self.assertIn(one, {"x", "y", "z"})
        self.assertEqual(self.store.scard("queue"), 2)

        rest = self.server.execute_command(["SPOP", "queue", "5"])
        self.assertTrue(rest.startswith(b"*2\r\n"))
        self.assertEqual(self.store.scard("queue"), 0)
        self.assertEqual(self.server.execute_command(["SPOP", "queue"]), b"$-1\r\n")

        self.store.set("str", "val")
        err = self.server.execute_command(["SPOP", "str"])
        self.assertTrue(err.startswith(b"-ERR WRONGTYPE"))


if __name__ == "__main__":
    unittest.main()
