Stop mutating caller-supplied `{"from_pool": ...}` attribute dicts in `Attribute.__init__`, so reusing the same dict across multiple nodes preserves the pool allocation.
