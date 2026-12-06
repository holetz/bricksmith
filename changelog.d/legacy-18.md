The portal gains an **assistant drawer** on every screen: a streamed chat (Server-Sent Events) over the `[ai]`
providers with the provider and model always visible and chosen in its settings, the screen's context attached only
when you send (and switchable off), read-only tools over the portal's own reads, per-answer and per-conversation
token usage with a budget and timeout (`[portal.assistant]`), and conversations kept in the user's state directory,
never in the repository, and clearable. Nothing reaches a provider until you press Send.
