Input fingerprints: a rewrite of a table that carries a version now reruns every reader of the table; before, a partition replaced
in place with the same row count was missed when another partition's count changed in the same rewrite.
