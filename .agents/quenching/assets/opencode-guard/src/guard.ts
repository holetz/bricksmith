/**
 * A fiação do plugin: o que cada hook da API de plugin V2 decide com o motor de `judge.ts`. A
 * superfície que o plugin usa vem como tipo estrutural, para o teste rodar sem o OpenCode.
 */
import { hostname } from "node:os"
import { basename, dirname, join } from "node:path"
import {
  changesOf, currentBranch, gitDir, inside, judgeCoauthor, judgeEdit, judgeEditContent, judgeShell, repository, verdict,
  NOBODY, type Env, type Found,
} from "./judge.ts"
import { isAbsolute, resolve } from "node:path"
import { realPath } from "./probe.ts"

/** O teto de uma shell sem limite declarado: 10 minutos, em ms. */
export const MAX_TIMEOUT_MS = 600_000
/** O teto de cada espera do ponteiro (ler a sessão, gravar a entrada), em ms. */
export const POINTER_WAIT_MS = 500

type Callback<T> = (input: T) => Promise<void> | void
type HookRegistrar<Spec> = <Name extends keyof Spec>(name: Name, callback: Callback<Spec[Name]>) => Promise<unknown>

export interface PermissionEvaluation {
  readonly sessionID: string
  readonly action: string
  readonly resources: ReadonlyArray<string>
  readonly metadata?: Record<string, unknown>
  effect: "allow" | "deny" | "ask"
  message?: string
}

/** O que o hook `tool` `execute.before` entrega; a chamada do Code Mode chega com `codemode: true`. */
export interface ToolCall {
  readonly tool: string
  readonly sessionID: string
  readonly codemode?: boolean
  input: unknown
}

export interface ShellCreate {
  command: string
  cwd: string
  timeout: number
  env: Record<string, string | undefined>
}

/** O que o guard lê de uma sessão: onde ela trabalha e, numa sessão filha, quem a lançou. */
export interface SessionFacts {
  readonly parentID?: string
  readonly directory?: string
}

/** O que o guard lê e escreve na sessão: os fatos dela e as entradas de instrução. */
export interface Host {
  session(sessionID: string): Promise<SessionFacts | null>
  /** Grava a entrada; `null` a remove. */
  instruction(sessionID: string, key: string, value: string | null): Promise<void>
}

export const POINTER_KEY = "quenching.spec"
export const PENDING_KEY = "quenching.pending"
/** O marcador que `adopt-worktree` deixa no diretório git de uma worktree ligada. */
export const PRIMARY_MARKER = "quenching-primary"
/** A trava de uma vaga: `quenching: <holder> · <session> · <host> · <date>` (`slots.py`). */
const LOCK_PREFIX = "quenching: "
const LOCK_SEP = " · "
/** A validade do marcador e das travas lidos para uma sessão. */
const CACHE_MS = 5_000
const PRIMARY_REASON =
  "quenching: this session works in a linked worktree and this path is in the primary checkout, outside it. " +
  "Only the primary's work area (the folder `cq git workarea` returns) is writable from here; " +
  "edit the same relative path inside the worktree; a deliberate write to the primary goes through `git -C`."
/** Os arquivos de configuração, na ordem em que `cq` os lê, e a área de trabalho legada. */
const CONFIGS = [join(".claude", "quenching.json"), join(".agents", "quenching.json")]
const LEGACY_WORK_AREA = ".quenching"
/** O id da ferramenta nativa, com ou sem o espaço de nomes (`opencode_`, `opencode.`). */
const WORKTREE_TOOL = /(?:^|[._])worktree_create$/
/** As ferramentas de edição, com ou sem o espaço de nomes: o `input` delas é o que o arquivo recebe. */
const EDIT_TOOL = /(?:^|[._])(?:edit|write|multiedit|patch|apply_patch)$/i
const WORKTREE_REFUSAL =
  "quenching: the native `worktree_create` makes a worktree outside the slot pool, with no lock, no `branch:` record and " +
  "no `worktreeSetup`. Take a slot with `/quenching-git branch` (`cq git worktree acquire`)."
const SURFACE = ["quenching/skills/", "quenching/references/", "quenching/assets/"]
const DEPLOYED = /\bcq\b[^\n;&|]*\bdeploy\b[^\n;&|]*--write\b/
const TESTED = /scripts\.toolchain\.test|verify_repo\.sh/
/** Os caminhos que, existindo no checkout, são um gate de testes conhecido. */
const GATE_PATHS = [join("scripts", "verify_repo.sh"), join("scripts", "toolchain")]
/** O que pode vir antes e depois de um comando declarado numa linha de shell. */
const BOUNDARY = "[\\s;&|()'\"]"
const PENDING_REASONS = {
  deploy: "a source of the deployed surface changed: run `python3 quenching/assets/bin/cq deploy --target . --write`",
  gate: "files changed since the last test run: run your repository's tests",
}

export interface GuardContext {
  readonly location: { readonly directory: string }
  readonly session: SessionSurface
  readonly permission: { readonly hook: HookRegistrar<{ evaluate: PermissionEvaluation }> }
  readonly shell: { readonly hook: HookRegistrar<{ "create.before": ShellCreate }> }
  readonly tool?: { readonly hook: HookRegistrar<{ "execute.before": ToolCall }> }
}

const SHELL_ACTIONS = new Set(["bash", "shell", "pwsh", "powershell"])
const EDIT_ACTIONS = new Set(["edit", "write", "patch", "apply_patch", "multiedit"])

const asText = (value: unknown): string | null => (typeof value === "string" && value ? value : null)

function commandOf(event: PermissionEvaluation): string | null {
  return asText(event.metadata?.command) ?? (event.resources.length ? event.resources.join(" ") : null)
}

function directoryOf(event: PermissionEvaluation, fallback: string): string {
  const meta = event.metadata ?? {}
  return asText(meta.cwd) ?? asText(meta.workdir) ?? asText(meta.directory) ?? fallback
}

const merge = (...all: Found[]): Found => ({
  deny: all.flatMap((found) => found.deny),
  ask: all.flatMap((found) => found.ask),
  warn: all.flatMap((found) => found.warn),
})

export interface Guard {
  /** Os avisos que ainda esperam entrega, por sessão. */
  readonly pending: Map<string, string[]>
  evaluate(event: PermissionEvaluation): Promise<void> | void
  shell(event: ShellCreate): void
  /**
   * Recusa a ferramenta nativa `worktree_create` com `shared.git.worktreeGuard` (sem ela, só avisa) e
   * uma edição cujo conteúdo o `guard-edits` recusa.
   */
  tool(event: ToolCall): void
  /** Regrava o ponteiro da spec de uma sessão, como a compactação pede. */
  pointer(sessionID: string): Promise<void>
}

/** O núcleo dos hooks de permissão e de shell, sem registrar nada. */
export function guard(
  env: Env, base: string, limit: number = MAX_TIMEOUT_MS, host?: Host, now: () => number = Date.now,
): Guard {
  const pending = new Map<string, string[]>()

  const note = (sessionID: string, warns: string[]): void => {
    if (!warns.length) return
    const held = pending.get(sessionID) ?? []
    for (const text of warns) if (!held.includes(text)) held.push(text)
    pending.set(sessionID, held)
  }

  // --- por sessão: o que se grava uma vez e o que muda com o trabalho ---------------------------

  const begun = new Set<string>()
  const owed = new Map<string, { deploy: boolean; gate: boolean }>()
  /** Um valor por sessão, válido por `CACHE_MS`: o marcador e as travas mudam durante a sessão. */
  const fresh = <T>(cache: Map<string, { value: T; at: number }>, key: string, compute: () => T): T => {
    const held = cache.get(key)
    if (held && now() - held.at < CACHE_MS) return held.value
    const value = compute()
    cache.set(key, { value, at: now() })
    return value
  }
  const primaries = new Map<string, { value: string | null; at: number }>()
  const holders = new Map<string, { value: boolean; at: number }>()

  /** O checkout primário que `adopt-worktree` registrou para esta worktree ligada, ou null. */
  const primaryOf = (sessionID: string): string | null =>
    fresh(primaries, sessionID, () => {
      const root = repository(env, base)
      const dir = root === null ? null : gitDir(env, root)
      const text = dir === null ? null : env.probe.read(join(dir, PRIMARY_MARKER))
      return text?.trim() || null
    })

  /** A raiz do checkout da sessão, que um diretório de instância abaixo dela não muda. */
  const sessionRoot = (): string => repository(env, base) ?? base

  /** Se a sessão é nomeada pela trava de uma vaga deste host no checkout primário `root`. */
  const holdsSlot = (sessionID: string, root: string): boolean =>
    fresh(holders, `${sessionID}\0${root}`, () => {
      const dir = join(root, ".git", "worktrees")
      const host = hostname()
      for (const name of env.probe.list?.(dir) ?? []) {
        const parts = (env.probe.read(join(dir, name, "locked")) ?? "").trim().split(LOCK_SEP)
        if (parts.length >= 3 && parts[0].startsWith(LOCK_PREFIX) && parts[1] === sessionID && parts[2] === host) {
          return true
        }
      }
      return false
    })

  /** Os comandos de teste que `root` declara em `proof.cost.scopes`, com os espaços normalizados. */
  const testScopes = (root: string): string[] => {
    for (const name of CONFIGS) {
      const text = env.probe.read(join(root, name))
      if (text === null) continue
      try {
        const scopes = JSON.parse(text.replace(/^\uFEFF/, ""))?.proof?.cost?.scopes
        return Object.values(scopes ?? {})
          .filter((value): value is string => typeof value === "string" && !!value.trim())
          .map((value) => value.trim().replace(/\s+/g, " "))
      } catch {
        return []
      }
    }
    return []
  }

  /** Se o guard sabe o que limpa o aviso de testes no checkout `root`. */
  const knowsGate = (root: string): boolean =>
    testScopes(root).length > 0 || GATE_PATHS.some((path) => env.probe.exists(join(root, path)))

  /** Se `command` roda os testes: um dos caminhos fixos ou um escopo declarado inteiro. */
  const runsTests = (command: string): boolean => {
    if (TESTED.test(command)) return true
    const line = command.replace(/\s+/g, " ")
    return testScopes(sessionRoot()).some((scope) => {
      const literal = scope.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
      return new RegExp(`(?:^|${BOUNDARY})${literal}(?:$|${BOUNDARY})`).test(line)
    })
  }

  /**
   * A área de trabalho que `cq git workarea` resolve para o checkout primário `main`, relativa a ele:
   * o `shared.workArea` declarado (relativo, sem `.` nem `..`), senão o `.quenching/` legado.
   */
  const workArea = (main: string): string => {
    for (const name of CONFIGS) {
      const text = env.probe.read(join(main, name))
      if (text === null) continue
      let value: unknown
      try {
        value = JSON.parse(text.replace(/^\uFEFF/, ""))?.shared?.workArea
      } catch {
        value = null
      }
      if (typeof value !== "string" || !value.trim()) return LEGACY_WORK_AREA
      const candidate = value.trim().replace(/[\\/]+$/, "")
      const full = resolve(main, candidate)
      return isAbsolute(candidate) || full === main || inside(main, full) === null ? LEGACY_WORK_AREA : candidate
    }
    return LEGACY_WORK_AREA
  }

  /** Se o caminho real fica na área de trabalho real de `main`, fora de um checkout aninhado nela. */
  const inWorkArea = (main: string, full: string): boolean => {
    const area = realPath(join(main, workArea(main)))
    const target = realPath(full)
    if (area === null || target === null || inside(area, target) === null) return false
    const nested = repository(env, dirname(target))
    return nested === null || inside(area, nested) === null
  }

  /** Uma sessão dona de uma vaga editando um caminho do checkout primário (decidido por `sessionID`). */
  const holderInPrimary = (sessionID: string, path: string): boolean => {
    if (!sessionID || sessionID === "-") return false
    const full = isAbsolute(path) ? resolve(path) : resolve(base, path)
    const root = repository(env, dirname(full))
    if (root === null || env.probe.isFile(join(root, ".git"))) return false
    return holdsSlot(sessionID, root) && !inWorkArea(root, full)
  }

  const pointerText = (directory: string): string | null => {
    // Os prefixos de `quenching/common/workref.py`; um nome que começa por data não é de spec.
    const found = /^((?:plan|feat|fix|hotfix|refactor|perf|docs|test|ci|build|chore|style|revert)\/(?!\d{4}-\d{2}-\d{2})(\d+))(?:-.*)?$/
      .exec(currentBranch(env, directory) ?? "")
    return found
      ? `quenching: this session is building spec ${found[2]} (branch ${found[1]}-…). ` +
        `Run \`cq specs status ${found[2]}\` to see its stage and next task before continuing.`
      : null
  }

  /** A resposta de `work`, ou null se ela falhar ou passar de `POINTER_WAIT_MS`: nunca rejeita. */
  const within = <T>(work: Promise<T>): Promise<T | null> =>
    new Promise((done) => {
      const timer = setTimeout(() => done(null), POINTER_WAIT_MS)
      void work.catch(() => null).then((value) => {
        clearTimeout(timer)
        done(value)
      })
    })

  // O ponteiro é cortesia: roda dentro da avaliação de permissão, então não a segura nem a derruba.
  const writePointer = async (sessionID: string): Promise<void> => {
    if (!host) return
    // O diretório é o da sessão, nunca o da instância do plugin. Uma filha já recebeu a tarefa de
    // quem a lançou; sem saber a sessão, nenhum ponteiro.
    const session = await within(host.session(sessionID))
    if (typeof session?.directory !== "string" || !session.directory || session.parentID) return
    // Sem branch de spec, `null` remove o ponteiro que a sessão tenha de antes.
    await within(host.instruction(sessionID, POINTER_KEY, pointerText(session.directory)))
  }

  const begin = async (sessionID: string): Promise<void> => {
    if (!host || begun.has(sessionID)) return
    begun.add(sessionID)
    await writePointer(sessionID)
  }

  const escapesToPrimary = (sessionID: string, path: string): boolean => {
    const main = primaryOf(sessionID)
    if (!main) return false
    const full = isAbsolute(path) ? resolve(path) : resolve(base, path)
    // Os três pelo caminho real, como no `guard-edits.py`: um link não leva para dentro do primário nem
    // tira de lá um checkout alcançado por link.
    const [primary, home, target] = [main, sessionRoot(), full].map(realPath)
    // Um caminho que passa do teto de links não se resolve: nega.
    if (primary === null || home === null || target === null) return true
    return inside(primary, target) !== null && inside(home, target) === null && !inWorkArea(main, full)
  }

  const track = async (sessionID: string, paths: string[], command: string | null): Promise<void> => {
    if (!host) return
    const state = owed.get(sessionID) ?? { deploy: false, gate: false }
    const before = `${state.deploy}${state.gate}`
    if (command) {
      if (DEPLOYED.test(command)) state.deploy = false
      if (state.gate && runsTests(command)) state.gate = false
    }
    for (const path of paths) {
      const rel = inside(base, isAbsolute(path) ? path : resolve(base, path))
      if (rel === null) continue
      state.gate ||= knowsGate(sessionRoot())
      if (SURFACE.some((prefix) => rel.startsWith(prefix))) state.deploy = true
    }
    owed.set(sessionID, state)
    if (before === `${state.deploy}${state.gate}`) return
    const reasons = [state.deploy ? PENDING_REASONS.deploy : "", state.gate ? PENDING_REASONS.gate : ""].filter(Boolean)
    await host.instruction(sessionID, PENDING_KEY, reasons.length ? reasons.join("; ") : null)
  }

  return {
    pending,
    pointer: writePointer,
    evaluate(event) {
      const action = event.action.toLowerCase()
      let found: Found | null = null
      let command: string | null = null
      const edited: string[] = []
      if (SHELL_ACTIONS.has(action)) {
        command = commandOf(event)
        if (!command) return
        const cwd = directoryOf(event, base)
        found = merge(judgeShell(env, command, cwd), judgeCoauthor(env, command, cwd))
      } else if (EDIT_ACTIONS.has(action) && event.resources.length) {
        edited.push(...event.resources)
        found = judgeEdit(env, edited, directoryOf(event, base))
        if (edited.some((path) => escapesToPrimary(event.sessionID, path) || holderInPrimary(event.sessionID, path))) {
          found.deny.push(PRIMARY_REASON)
        }
      }
      if (!found) return
      const { decision, text } = verdict(found)
      // O `ask` do OpenCode não chega a ninguém sob `--auto`, que o hook não distingue: nega.
      if (decision === "deny" || decision === "ask") {
        event.effect = "deny"
        event.message = decision === "ask" ? `${text} ${NOBODY}` : text
        return host ? begin(event.sessionID) : undefined
      }
      if (decision === "warn") note(event.sessionID, found.warn)
      if (!host) return
      return begin(event.sessionID).then(() => track(event.sessionID, edited, command))
    },
    tool(event) {
      if (WORKTREE_TOOL.test(event.tool)) {
        if (env.rules.at(base)?.git.worktreeGuard === true) throw new Error(WORKTREE_REFUSAL)
        note(event.sessionID, [`${WORKTREE_REFUSAL} (\`shared.git.worktreeGuard\` refuses it)`])
        return
      }
      if (!EDIT_TOOL.test(event.tool)) return
      const changes = changesOf(event.input)
      if (!changes.length) return
      const { decision, text } = verdict(judgeEditContent(env, changes, base))
      if (decision === "deny") throw new Error(text)
    },
    shell(event) {
      // Nenhum `core.hooksPath` é injetado: os githooks do repositório aberto rodam o launcher que ele
      // fornece, então só o `hookspath` que o próprio clone declarou (opt-in humano) os ativa.
      if (!Number.isFinite(event.timeout) || event.timeout <= 0 || event.timeout > limit) event.timeout = limit
    },
  }
}

/** A superfície de sessão que o `register` usa além dos hooks de permissão e de shell. */
export interface SessionSurface {
  get(input: { sessionID: string }): Promise<{ readonly parentID?: string; readonly location?: { readonly directory?: string } }>
  instructions: { entry: { put(input: { sessionID: string; key: string; value: string }): Promise<unknown>; remove(input: { sessionID: string; key: string }): Promise<unknown> } }
  hook: HookRegistrar<{ compaction: { readonly sessionID: string } }>
}

const hostOf = (session: SessionSurface): Host => ({
  session: async (sessionID) => {
    const info = await session.get({ sessionID })
    return { parentID: info.parentID, directory: info.location?.directory }
  },
  instruction: async (sessionID, key, value) =>
    void (await (value === null
      ? session.instructions.entry.remove({ sessionID, key })
      : session.instructions.entry.put({ sessionID, key, value }))),
})

/** Registra os hooks do guard no contexto do plugin. */
export async function register(ctx: GuardContext, env: Env, limit?: number): Promise<Guard> {
  const wired = guard(env, ctx.location.directory, limit, hostOf(ctx.session))
  await ctx.permission.hook("evaluate", (event) => wired.evaluate(event))
  await ctx.shell.hook("create.before", (event) => wired.shell(event))
  await ctx.tool?.hook("execute.before", (event) => wired.tool(event))
  await ctx.session.hook("compaction", (event) => wired.pointer(event.sessionID))
  return wired
}
