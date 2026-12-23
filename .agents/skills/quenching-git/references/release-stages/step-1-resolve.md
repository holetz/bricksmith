# /quenching-git release — step 1, read where the release stands

**The conducting spec**: `spec:<id>` of the input; else the `window.spec` of
`git_read(verb="window_show")` under the integration flow; else the open spec titled
`Release <YYYY-MM-DD> — <n>` (`specs_read(verb="list")`), asked when there are several; else none.

```text
git_read(verb="release_status", spec=<id>, remote="<remote>")   # no spec= when there is none
```

- **Exit 0** → show one line per stage (`done`, `open` or `off`, with its `why`) and go to the step of
  `next`; `next: null` → the release is over: report it and stop.
- **Exit 1** → the same, and the `findings` name a stage the configuration asks for and cannot have.
  Report them once.
- **Exit 2** → stop with the `message` and the `remedy`.

`signal` holds what each stage left; `settings` holds the declared `testIndex`, `executorRoot`, `run`
and `workItemType`. `test` on with no spec, under `promotion: merge` → step 2 first: the release
carries the whole inventory. With no spec at all, whatever reaches the integration branch after the
promote reads as `promote` open again: finish the release under way before starting another.
