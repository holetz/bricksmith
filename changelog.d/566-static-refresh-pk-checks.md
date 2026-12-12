`static_refresh` and `overwrite` now enforce a declared primary key on the input even when `keys` equals `primary_key`, so a null or duplicate key raises `WriteCheckError` instead of being written.
