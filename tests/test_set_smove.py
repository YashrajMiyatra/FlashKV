import unittest
from flashkv.server import FlashKVServer


class TestSetMoveCommand(unittest.TestCase):
    def setUp(self):
        self.server = FlashKVServer(enable_aof=False)
        self.store = self.server.store

    def test_smove_and_wrongtype_guards(self):
        self.store.sadd("src", "a", "b")
        self.store.sadd("dst", "c")

        self.assertEqual(self.server.execute_command(["SMOVE", "src", "dst", "a"]), b":1\r\n")
        self.assertEqual(self.store.smembers("src"), ["b"])
        self.assertEqual(self.store.smembers("dst"), ["a", "c"])
        self.assertEqual(self.server.execute_command(["SMOVE", "src", "dst", "missing"]), b":0\r\n")
        self.assertEqual(self.server.execute_command(["SMOVE", "src", "src", "b"]), b":1\r\n")

        self.store.set("notset", "x")
        err = self.server.execute_command(["SMOVE", "src", "notset", "b"])
        self.assertTrue(err.startswith(b"-ERR WRONGTYPE"))


if __name__ == "__main__":
    unittest.main()
