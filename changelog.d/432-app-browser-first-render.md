The monitoring app's browser tests open the page through one helper that decides at the `load` event whether
the first render happened: a render lost to a transport failure of static assets (a module request reset, which the
browser never retries) is opened once more with a warning naming the assets, and any other empty page fails at once
with the failed requests, refused responses and console instead of a 30 s selector timeout.
