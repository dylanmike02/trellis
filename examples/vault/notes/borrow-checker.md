---
aliases: [Borrow checker]
tags: rust, rust/lifetimes
status: draft
created: 2024-05-02
---
# The borrow checker

Builds on [[Move semantics]].

## Two rules

1. Any number of shared references, or
2. exactly one mutable reference.

This is why [[Cache.get]] takes `&mut self`: a lookup also updates recency.
