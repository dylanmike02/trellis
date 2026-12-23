---
title: LRU cache
tags: [design, rust]
status: draft
priority: 2
---
# LRU cache

Evicts the least recently used entry. A map gives O(1) lookup, a queue keeps the order.

| Part | Where |
|------|-------|
| Python | [[src/lru.py#LRUCache\|LRUCache]] |
| Rust | [[src/cache.rs]] |

See [ownership](ownership.md#moves) for why the Rust version clones keys. #performance
