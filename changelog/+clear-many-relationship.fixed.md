Removing every peer of a cardinality-many relationship is now sent to Infrahub by `save()` and `update()`. Before, the empty list was left out of the mutation and the node kept its peers.
