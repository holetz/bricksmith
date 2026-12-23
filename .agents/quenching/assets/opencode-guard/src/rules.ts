import { dirname, join, resolve } from "node:path"
import type { Probe } from "./probe.ts"

/** Onde o deploy deixa o `rules.json` (o mesmo que os hooks Python leem). */
export const RELATIVE = join(".agents", "quenching", "assets", "hooks", "rules.json")
/** Dentro deste prazo a regra em memória vale sem tocar o disco. */
export const TTL_MS = 5000

export type Section = Record<string, unknown>
export interface Rules {
  readonly path: string
  readonly constants: Section
  readonly git: Section
  readonly generated: Section
  /** O que o `guard-edits` recusa pelo conteúdo: caminhos, expressões e padrões de vazamento. */
  readonly edits: Section
}

interface Entry {
  stamp: number | null
  checked: number
  rules: Rules | null
}

const section = (document: Record<string, unknown>, key: string): Section => {
  const value = document[key]
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Section) : {}
}

/**
 * Lê o `rules.json` uma vez e recarrega quando o arquivo muda. Ausente, ilegível ou malformado,
 * a resposta é vazia e o chamador abre (fail-open).
 */
export class RulesReader {
  private readonly entries = new Map<string, Entry>()
  private readonly walked = new Map<string, { path: string | null; checked: number }>()

  constructor(private readonly probe: Probe, private readonly now: () => number = Date.now) {}

  /** O `rules.json` do repositório mais próximo acima de `start`, ou null. */
  find(start: string): string | null {
    const key = resolve(start)
    const cached = this.walked.get(key)
    const at = this.now()
    if (cached && at - cached.checked < TTL_MS) return cached.path
    let path = key
    let found: string | null = null
    for (;;) {
      const candidate = join(path, RELATIVE)
      if (this.probe.isFile(candidate)) {
        found = candidate
        break
      }
      const parent = dirname(path)
      if (parent === path) break
      path = parent
    }
    this.walked.set(key, { path: found, checked: at })
    return found
  }

  /** As regras do repositório que contém `start`, ou null quando não há. */
  at(start: string | null | undefined): Rules | null {
    if (!start) return null
    const path = this.find(start)
    if (!path) return null
    const at = this.now()
    const entry = this.entries.get(path)
    if (entry && at - entry.checked < TTL_MS) return entry.rules
    const stamp = this.probe.stamp(path)
    if (entry && entry.stamp === stamp) {
      entry.checked = at
      return entry.rules
    }
    const rules = stamp === null ? null : this.parse(path)
    this.entries.set(path, { stamp, checked: at, rules })
    return rules
  }

  private parse(path: string): Rules | null {
    const text = this.probe.read(path)
    if (text === null) return null
    try {
      const document = JSON.parse(text.charCodeAt(0) === 0xfeff ? text.slice(1) : text)
      if (!document || typeof document !== "object" || Array.isArray(document)) return null
      return {
        path,
        constants: section(document, "constants"),
        git: section(document, "git"),
        generated: section(document, "generated"),
        edits: section(document, "edits"),
      }
    } catch {
      return null
    }
  }
}
