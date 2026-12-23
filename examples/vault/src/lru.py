"""LRU cache. Design notes: [[LRU cache]]."""
from collections import OrderedDict

DEFAULT_CAPACITY = 128


class LRUCache:
    def __init__(self, capacity=DEFAULT_CAPACITY):
        self.capacity = capacity
        self._items = OrderedDict()

    def lookup(self, key):
        self._items.move_to_end(key)
        return self._items[key]

    def insert(self, key, value):
        self._items[key] = value
        self._items.move_to_end(key)
        if len(self._items) > self.capacity:
            self._items.popitem(last=False)
