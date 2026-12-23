import { Plugin } from "@opencode/plugin"
import { register } from "./guard.ts"
import { disk } from "./probe.ts"
import { RulesReader } from "./rules.ts"

export default Plugin.define({
  id: "quenching-guard",
  async setup(ctx) {
    const options = ctx.options as Record<string, unknown>
    const limit = typeof options.maxTimeoutMs === "number" ? options.maxTimeoutMs : undefined
    await register(ctx, { probe: disk, rules: new RulesReader(disk), env: process.env }, limit)
  },
})
