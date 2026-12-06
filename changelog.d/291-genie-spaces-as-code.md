A Genie space is declared in Python (`GenieSpaceSpec` in the files listed by `[bundle] genie_spaces`) and rendered as a
`genie_spaces` bundle resource: table sources by task id resolve to the physical names of the project mappings, and the
serialized body is canonical (sorted arrays, content-derived ids), so rendering twice is byte-identical. Declarations
that break the documented API limits fail `bricksmith bundle validate`. A Free Edition deploy created the space, a second
deploy changed nothing and the destroy removed it. See [Genie spaces as code](docs/how-to/genie-spaces.md).
