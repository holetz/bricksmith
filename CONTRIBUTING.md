# Contributing to bricksmith

Thank you for considering a contribution. This file describes how a change travels from an idea to
the default branch.

## Before you start

- Search the existing issues first; open one for anything larger than a small fix, so the approach
  can be agreed before the work.
- Questions and discussion go to GitHub Issues (https://github.com/holetz/bricksmith/issues).

## Making a change

1. Fork the repository and create a branch from the default branch.
2. Keep each pull request focused on one change, with tests where the change has behavior.
3. Run the project's checks locally before opening the pull request.
4. Record a user-visible or security change as one file under `changelog.d/`
   (`<spec id>-<handle>.md`), never as a bullet in `CHANGELOG.md`; see `changelog.d/README.md`.
5. Open the pull request and fill in its template. A maintainer reviews every change before it is
   merged.

## Sign your commits (Developer Certificate of Origin)

Every commit must carry a `Signed-off-by:` line, which asserts that you wrote the change or
otherwise have the right to submit it under the project's license, as stated in the Developer
Certificate of Origin 1.1 (see the `DCO` file). Add it with `git commit -s`.

## Code of conduct

Everyone taking part in this project is expected to follow its code of conduct
(`CODE_OF_CONDUCT.md`).
