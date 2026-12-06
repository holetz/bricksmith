`bricksmith.ops.ChatCardAdapter` delivers alerts to a chat webhook as structured cards. `format_card` builds the
vendor-neutral card: a title, a summary and `Alert`/`Run`/`Details` sections of facts, kept under a byte limit and
marked `truncated` when cut. The webhook URL is given only as a `secret:<scope>/<key>` reference, resolved on the
first delivery, and never appears in errors. See [Operations](docs/how-to/operations.md#chat-cards).
