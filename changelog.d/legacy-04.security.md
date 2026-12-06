Security: the OpenAI-compatible client no longer follows HTTP redirects. urllib re-issued a 301/302/303 answer to the
`Location` host with the `Authorization: Bearer` header, so a redirecting endpoint received the key. Every HTTP call
under `bricksmith.ai` (the client and `bricksmith ai proxy`) now sends through one non-following opener; a 3xx answer
fails with `AIProviderError` naming the status.
