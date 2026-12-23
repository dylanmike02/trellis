//! LRU cache. Design notes: [[LRU cache]].
use std::collections::{HashMap, VecDeque};

pub struct Cache<V> {
    capacity: usize,
    items: HashMap<String, V>,
    order: VecDeque<String>,
}

impl<V> Cache<V> {
    pub fn new(capacity: usize) -> Self {
        Self { capacity, items: HashMap::new(), order: VecDeque::new() }
    }

    // Needs `&mut self`, see [[Borrow checker#Two rules]].
    pub fn get(&mut self, key: &str) -> Option<&V> {
        self.order.retain(|k| k != key);
        self.order.push_back(key.to_string());
        self.items.get(key)
    }
}
