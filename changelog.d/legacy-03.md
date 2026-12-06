A static copier template for new projects lives in `template/`: five neutral questions (project name, logical catalog and
schema, shared or dedicated scopes, optional Claude Code guidance), a pinned `bricksmith` dependency, synthetic tasks and a
registry seed. It runs nothing on render or update (no hooks, tasks or CI) and never renders `.env`. A real copier run rendered
all four answer combinations twice and updated an edited project; installing the pinned release wheel and deploying a rendered
project are not yet proven. See [Project template](docs/how-to/template.md).
