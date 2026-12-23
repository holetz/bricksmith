**Fixed**: the Costs screen and its summary never add money of different currencies and never show usage with no list
price as zero. The warehouse line shows one currency and lists the others, a failed run billed in two currencies is one
run toward the count and the limit of 50, every money cell reads `no list price` or `at least` by what was priced, and a
refresh that fails says the figures may be out of date. See [Costs in the portal](docs/how-to/costs.md).
