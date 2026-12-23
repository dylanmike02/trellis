---
title: Ownership
aliases: [Move semantics]
tags: [rust]
status: done
---
# Ownership

Every value has one owner. When the owner goes out of scope, the value is dropped.

## Moves

Passing a value moves it, see [[Borrow checker#Two rules|the two rules]] for the alternative.
