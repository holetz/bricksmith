Deployment units: a project may declare `[units.<name>]` (`root`, `select`, `owns`), each a bundle root with its own
state. Every resource gets exactly one owner — a job goes where most of its tasks live, schemas follow their tasks,
volumes their schema, catalogs the tasks of their schemas — or a justified `owns` override; ties and resources with no
basis fail validation. `bricksmith bundle units` lists the owners with the reason; `bundle resources`, `validate` and
`plan` take `--unit`, a unit plan runs in the unit root and fails on another unit's resource, and `bundle apply` deploys
a saved unit plan from its root. `load_resources` builds only the unit of its bundle root. Projects without units are
unchanged. See [Bundles and jobs](docs/how-to/bundles-and-jobs.md#deployment-units).
