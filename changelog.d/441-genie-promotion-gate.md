Genie agents reach a **protected target** only through a benchmark gate: `bundle apply --apply` and
`bundle genie-preflight --apply` refuse (`genie_gate_refused`) an agent change unless a `genie-rehearse` run of the
deployed revision for that target graded benchmarks, regressed nothing the published agent passed and meets the
optional `genie_min_pass_rate`; a plan that deletes or recreates an agent is refused unless the target lists it in
`genie_recreate`. Each gated deploy stamps the agent's body and revision in a workspace ledger beside the deploy marker
(last five per agent), and the new `bundle genie-rollback` restores an earlier body (preview by default). The template
now ignores `.bricksmith/`.
