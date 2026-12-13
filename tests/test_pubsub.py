import unittest
from flashkv.server import FlashKVServer


class TestPubSub(unittest.TestCase):
    def setUp(self):
        self.server = FlashKVServer(enable_aof=False)
        self.broker = self.server.pubsub

    def test_exact_subscribe_publish_unsubscribe(self):
        received = []
        cb = lambda ch, msg, pat: received.append((ch, msg, pat))
        self.assertEqual(self.broker.subscribe("events:orders", cb), 1)

        count = self.broker.publish("events:orders", "order_created")
        self.assertEqual(count, 1)
        self.assertEqual(received, [("events:orders", "order_created", None)])

        self.assertTrue(self.broker.unsubscribe("events:orders", cb))
        self.assertFalse(self.broker.unsubscribe("events:orders", cb))
        self.assertEqual(self.broker.publish("events:orders", "ignored"), 0)

    def test_pattern_psubscribe_and_introspection(self):
        events = []
        pcb = lambda ch, msg, pat: events.append((ch, msg, pat))
        self.broker.psubscribe("metrics.*", pcb)

        cb = lambda ch, msg, pat: events.append((ch, msg, pat))
        self.broker.subscribe("metrics.cpu", cb)

        delivered = self.broker.publish("metrics.cpu", "85%")
        self.assertEqual(delivered, 2)
        self.assertEqual(len(events), 2)
        self.assertEqual(self.broker.channels("metrics.*"), ["metrics.cpu"])
        self.assertEqual(self.broker.numsub("metrics.cpu", "other"), [("metrics.cpu", 1), ("other", 0)])
        self.assertEqual(self.broker.numpat(), 1)
        self.assertTrue(self.broker.punsubscribe("metrics.*", pcb))
        self.assertEqual(self.broker.numpat(), 0)

    def test_server_resp_publish_and_pubsub(self):
        inbox = []
        self.broker.subscribe("news", lambda ch, m, p: inbox.append(m))
        res = self.server.execute_command(["PUBLISH", "news", "hello"])
        self.assertEqual(res, b":1\r\n")
        self.assertEqual(inbox, ["hello"])

        ch_res = self.server.execute_command(["PUBSUB", "CHANNELS"])
        self.assertIn(b"news", ch_res)

        numsub_res = self.server.execute_command(["PUBSUB", "NUMSUB", "news"])
        self.assertIn(b"news", numsub_res)
        self.assertIn(b"1", numsub_res)


if __name__ == "__main__":
    unittest.main()
