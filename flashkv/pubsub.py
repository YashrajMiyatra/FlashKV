"""
In-Memory Pub/Sub Broker for FlashKV.
Supports exact channel subscriptions, glob pattern subscriptions (PSUBSCRIBE),
message fan-out delivery, and channel/subscriber introspection.
"""

from __future__ import annotations
from collections import defaultdict
import fnmatch
from typing import Callable, Dict, List, Optional, Set, Tuple


SubscriberCallback = Callable[[str, str, Optional[str]], None]


class PubSubBroker:
    """Thread-safe / single-process Pub/Sub message broker supporting exact and pattern topics."""

    def __init__(self) -> None:
        self._channels: Dict[str, Set[SubscriberCallback]] = defaultdict(set)
        self._patterns: Dict[str, Set[SubscriberCallback]] = defaultdict(set)

    def subscribe(self, channel: str, callback: SubscriberCallback) -> int:
        """Registers a callback for exact channel messages. Returns total subscriptions for channel."""
        self._channels[channel].add(callback)
        return len(self._channels[channel])

    def unsubscribe(self, channel: str, callback: SubscriberCallback) -> bool:
        """Removes callback from channel. Returns True if callback was subscribed."""
        subs = self._channels.get(channel)
        if not subs or callback not in subs:
            return False
        subs.remove(callback)
        if not subs:
            del self._channels[channel]
        return True

    def psubscribe(self, pattern: str, callback: SubscriberCallback) -> int:
        """Registers a callback for glob pattern channel matching. Returns pattern subscriber count."""
        self._patterns[pattern].add(callback)
        return len(self._patterns[pattern])

    def punsubscribe(self, pattern: str, callback: SubscriberCallback) -> bool:
        """Removes pattern subscription callback."""
        subs = self._patterns.get(pattern)
        if not subs or callback not in subs:
            return False
        subs.remove(callback)
        if not subs:
            del self._patterns[pattern]
        return True

    def publish(self, channel: str, message: str) -> int:
        """
        Delivers message to all exact channel subscribers and matching pattern subscribers.
        Returns total number of recipient deliveries.
        """
        delivered = 0
        for cb in list(self._channels.get(channel, ())):
            cb(channel, message, None)
            delivered += 1

        for pattern, subs in list(self._patterns.items()):
            if fnmatch.fnmatchcase(channel, pattern):
                for cb in list(subs):
                    cb(channel, message, pattern)
                    delivered += 1

        return delivered

    def channels(self, pattern: str = "*") -> List[str]:
        """Returns sorted list of active channels matching pattern."""
        return sorted(ch for ch in self._channels if fnmatch.fnmatchcase(ch, pattern))

    def numsub(self, *channels: str) -> List[Tuple[str, int]]:
        """Returns (channel, subscriber_count) pairs for requested channels."""
        return [(ch, len(self._channels.get(ch, ()))) for ch in channels]

    def numpat(self) -> int:
        """Returns number of unique active pattern subscriptions."""
        return len(self._patterns)
