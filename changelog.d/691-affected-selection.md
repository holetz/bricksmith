`bricksmith tasks affected` selects fewer tests for a change behind two lists of quoted module names, a type-only
import or a web asset under a package `static` directory. `scripts/verify_affected.sh` leaves a selection too large
for a worker to CI, with exit 20.
