A fidelity sheet maps each requested panel element to a built one. `bricksmith fidelity check` reads a TOML sheet and a
dashboard file offline and fails on a requested element with no built one, a built element nobody requested, an unknown
or shared built id and a duplicated request. Exit `4` on a finding. See [Dashboards as code](docs/how-to/dashboards-as-code.md).
