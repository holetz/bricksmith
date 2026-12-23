**Fixed**: details of the portal's screens. In *Runs*, the plan-versus-actual chart has a legend naming the state of each
colour. A long name with no spaces wraps in the *Runs*, *Models* and *Quality* tables instead of pushing the state out of
view. *About* and the command of *Portfolio* use the whole width. An epic keeps its breadcrumb, and the focus on it, while
it loads. Placeholders read at 4.5:1 in both themes. The browser suite now holds every built-in screen, filled with long
names, to these limits (`docs/how-to/portal.md`).
The unused properties `--secondary`, `--on-secondary`, `--running-bg`, `--running-fg`, `--unknown-bg`,
`--unknown-fg`, `--shadow` and `--text-lg` of the portal's stylesheet are gone: a project screen that reads one uses
`--accent-soft`, `--on-accent-soft`, `--sunken`, `--text` or `--design-text-size-section` instead
(`docs/how-to/portal-screens.md`).
