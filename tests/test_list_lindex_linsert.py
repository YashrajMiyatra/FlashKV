import unittest

from flashkv.server import FlashKVServer


class TestListLindexLinsert(unittest.TestCase):
    def setUp(self):
        self.server = FlashKVServer(enable_aof=False)

    def test_lindex_command(self):
        self.server.execute_command(["RPUSH", "nums", "one", "two", "three"])
        self.assertEqual(self.server.execute_command(["LINDEX", "nums", "0"]), b"$3\r\none\r\n")
        self.assertEqual(self.server.execute_command(["LINDEX", "nums", "-1"]), b"$5\r\nthree\r\n")
        self.assertEqual(self.server.execute_command(["LINDEX", "nums", "9"]), b"$-1\r\n")
        self.assertEqual(self.server.execute_command(["LINDEX", "missing", "0"]), b"$-1\r\n")
        self.assertIn(b"-ERR", self.server.execute_command(["LINDEX", "nums"]))

    def test_linsert_before_after_and_edge_cases(self):
        self.assertEqual(self.server.execute_command(["LINSERT", "missing", "BEFORE", "x", "y"]), b":0\r\n")
        self.server.execute_command(["RPUSH", "letters", "a", "c"])

        self.assertEqual(self.server.execute_command(["LINSERT", "letters", "BEFORE", "c", "b"]), b":3\r\n")
        self.assertEqual(self.server.execute_command(["LINSERT", "letters", "after", "c", "d"]), b":4\r\n")
        self.assertEqual(self.server.execute_command(["LINSERT", "letters", "BEFORE", "zzz", "q"]), b":-1\r\n")

        self.assertEqual(self.server.store.lrange("letters", 0, -1), ["a", "b", "c", "d"])
        self.assertIn(b"-ERR", self.server.execute_command(["LINSERT", "letters", "MIDDLE", "a", "x"]))

    def test_wrongtype_errors(self):
        self.server.execute_command(["SET", "strkey", "hello"])
        self.assertIn(b"WRONGTYPE", self.server.execute_command(["LINDEX", "strkey", "0"]))
        self.assertIn(b"WRONGTYPE", self.server.execute_command(["LINSERT", "strkey", "BEFORE", "a", "b"]))


if __name__ == "__main__":
    unittest.main()
