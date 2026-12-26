A row written to a file log after a line that was cut is no longer lost: it starts on a line of its own. A JSON-lines
file now ends its lines at a newline only, so a text holding U+2028, U+2029 or U+0085 no longer breaks a read.
