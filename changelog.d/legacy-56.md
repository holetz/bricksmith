A stability or model monitor whose declared settings table does not exist yet runs with its declared config
instead of failing the check: a missing table reads as no rows, the same rule the app's reader uses, while any other
read failure (permission, malformed table) still refuses naming the table.
