"""The key registry: every configuration key, once, with what an editor needs to show and write it.

One entry per editable leaf (`shared.autonomy.maxWorkers`) and one per structured catalog, which
is read-only (`specs.subjects`). Each entry carries its type, default, category, scope, reader and
its copy in English and pt-BR. `cq config schema` prints it for the OpenCode settings page;
`cq config set` validates against it; `test_config_schema.py` holds it equal to
`plugin-configuration.md`'s table and to the seed.

Scope says which layer may hold the key:

- `project` — the team's contract, in `.agents/quenching.json`; a local value is ignored and
  flagged, and an editor shows the key locked to the project layer;
- `machine` — this checkout on this machine (slot limits, the work host, context budgets): the
  local layer wins over the project;
- `either` — the project wins, and the local layer fills a key the project leaves out;
- `private` — one person's, on one machine: the local and user layers hold it, and the versioned
  file is refused.
"""
from __future__ import annotations

import re

from quenching.common.output import printable
from quenching.config.autonomy import COMPLEXITY, DEFAULTS as AUTONOMY, EXECUTE_VIA, MERGE
from quenching.config.ci import DEFAULTS as CI, ENFORCE as CI_ENFORCE
from quenching.config.host import DEFAULTS as WORK_HOST
from quenching.session.commands.context import BUDGETS
from quenching.session.cachebar import COST_STYLES, DEFAULTS as CACHE_BAR, TTL_CHOICES
from quenching.session.quotabar import DEFAULTS as QUOTA_BAR, MIN_INTERVAL_SECONDS

SCOPES = ("project", "machine", "either", "private")
TYPES = ("string", "integer", "boolean", "enum", "paths", "strings", "prose", "number", "object")

CATEGORIES = (
    ("worktrees", "Worktrees and isolation", "Worktrees e isolamento"),
    ("workspace", "Workspace files", "Arquivos de workspace"),
    ("autonomy", "Autonomy and orchestration", "Autonomia e orquestração"),
    ("specs", "Specs and cards", "Specs e cards"),
    ("git", "Git and PR", "Git e PR"),
    ("proof", "Proof and tests", "Prova e testes"),
    ("ops", "Operations", "Operações"),
    ("knowledge", "Knowledge", "Conhecimento"),
    ("components", "Skills and components", "Skills e componentes"),
    ("cache", "Prompt cache", "Cache de prompt"),
    ("quota", "Subscription quota", "Cota da assinatura"),
    ("portal", "Project portal", "Portal do projeto"),
)

SLOTS = {"min": 4, "max": 12, "waitMinutes": 30, "pollSeconds": 30, "setupIdempotent": False,
         "location": "sibling"}

_ENTRIES: list[dict] = []


def _k(key: str, type_: str, default, category: str, scope: str, reader: str,
       en: tuple[str, str], pt: tuple[str, str], **extra) -> None:
    _ENTRIES.append({"key": key, "type": type_, "default": default, "category": category,
                     "scope": scope, "reader": reader, "editable": type_ != "object",
                     "copy": {"en": {"title": en[0], "summary": en[1]},
                              "pt-BR": {"title": pt[0], "summary": pt[1]}}, **extra})


# — Worktrees and isolation —
_k("shared.worktreeSlots.min", "integer", SLOTS["min"], "worktrees", "machine",
   "cq git stale / prune",
   ("Warm slots kept", "Free worktree slots cleanup never removes."),
   ("Slots mantidos", "Slots livres que a limpeza nunca remove."), minimum=1)
_k("shared.worktreeSlots.max", "integer", SLOTS["max"], "worktrees", "machine",
   "cq git worktree acquire",
   ("Slot ceiling", "At most this many worktree slots; at the limit, acquire waits or stops."),
   ("Limite de slots", "No máximo este número de slots; no limite, o acquire espera ou para."),
   minimum=1)
_k("shared.worktreeSlots.waitMinutes", "integer", SLOTS["waitMinutes"], "worktrees", "machine",
   "cq git worktree acquire --wait",
   ("Wait for a slot (minutes)", "How long acquire --wait waits before telling the human."),
   ("Espera por slot (minutos)", "Quanto o acquire --wait espera antes de avisar a pessoa."),
   minimum=1)
_k("shared.worktreeSlots.pollSeconds", "integer", SLOTS["pollSeconds"], "worktrees", "machine",
   "cq git worktree acquire --wait",
   ("Poll interval (seconds)", "How often a waiting acquire looks for a free slot."),
   ("Intervalo de consulta (segundos)", "De quanto em quanto tempo o acquire procura um slot."),
   minimum=1)
_k("shared.worktreeSlots.location", "enum", SLOTS["location"], "worktrees", "machine",
   "cq git worktree acquire / release / migrate",
   ("Where new slots go", "Beside the repository (sibling) or in its .worktrees/ folder (inside)."),
   ("Onde os slots novos nascem", "Ao lado do repositório (sibling) ou na pasta .worktrees/ "
                                  "dele (inside)."),
   choices=["sibling", "inside"])
_k("shared.worktreeSlots.setupIdempotent", "boolean", SLOTS["setupIdempotent"], "worktrees",
   "project", "cq specs doctor",
   ("Setup is idempotent", "The worktree setup is safe to run again over a reused slot."),
   ("Setup é idempotente", "O setup pode rodar de novo sobre um slot reutilizado."))
_k("shared.worktreeSetup", "string", None, "worktrees", "project", "cq git worktree acquire / add",
   ("Worktree setup command", "Shell command run inside a slot after each acquire."),
   ("Comando de setup do worktree", "Comando executado dentro do slot após cada acquire."))
_k("shared.sharedPaths", "paths", [], "worktrees", "project", "cq git worktree link",
   ("Shared paths", "Repo-relative paths linked into every worktree from one store."),
   ("Caminhos compartilhados", "Caminhos ligados em todo worktree a partir de um só lugar."))
_k("shared.workArea", "string", None, "worktrees", "project",
   "cq git workarea, cq git worktree link, cq specs handoff write",
   ("Work area", "Repo-relative folder for agents' temporary files, by subject; shared by every "
                 "worktree."),
   ("Área de trabalho", "Pasta dos arquivos temporários dos agentes, por assunto; compartilhada "
                        "por todo worktree."))
_k("shared.regenerablePaths", "paths", [], "worktrees", "project",
   "cq git worktree retire / release, cq git stale",
   ("Regenerable paths", "Ignored paths that may be discarded with a worktree (caches)."),
   ("Caminhos regeneráveis", "Caminhos ignorados que podem ser descartados (caches)."))
_k("shared.buildDirs", "strings", [], "worktrees", "project", "cq git builds",
   ("Build folders", "Folders outside the repository whose contents cleanup lists and, on your "
                     "confirmation, removes."),
   ("Pastas de build", "Pastas fora do repositório cujo conteúdo a limpeza lista e, com a sua "
                       "confirmação, apaga."))
_k("shared.workHost.target", "string", WORK_HOST["target"], "worktrees", "machine",
   "cq config host",
   ("Work host", "Where heavy commands run: an ssh host or a Docker context; empty runs here."),
   ("Host de trabalho", "Onde comandos pesados rodam: host ssh ou contexto Docker; vazio é local."))
_k("shared.workHost.dockerContext", "string", WORK_HOST["dockerContext"], "worktrees", "machine",
   "cq config host", ("Docker context", "The Docker context the work host uses."),
   ("Contexto Docker", "O contexto Docker usado pelo host de trabalho."))
_k("shared.workHost.runner", "string", WORK_HOST["runner"], "worktrees", "machine",
   "cq config host", ("Runner", "The command that runs work on the host."),
   ("Runner", "O comando que executa o trabalho no host."))
_k("shared.workHost.remoteRoot", "string", WORK_HOST["remoteRoot"], "worktrees", "machine",
   "cq config host", ("Remote root", "The directory the repository syncs to on the host."),
   ("Raiz remota", "O diretório para onde o repositório é sincronizado no host."))
_k("shared.workHost.syncFlags", "strings", WORK_HOST["syncFlags"], "worktrees", "machine",
   "cq config host", ("Sync flags", "rsync flags for the sync to the host."),
   ("Flags de sincronização", "Flags do rsync na sincronização com o host."))
_k("shared.workHost.syncExclude", "paths", WORK_HOST["syncExclude"], "worktrees", "machine",
   "cq config host", ("Sync exclusions", "Paths never synced to the host."),
   ("Exclusões da sincronização", "Caminhos que nunca vão para o host."))
_k("shared.workHost.pullBack", "paths", WORK_HOST["pullBack"], "worktrees", "machine",
   "cq config host", ("Pull back", "Paths copied back from the host after a run."),
   ("Trazer de volta", "Caminhos copiados do host depois de uma execução."))
_k("shared.workHost.protectedPaths", "paths", WORK_HOST["protectedPaths"], "worktrees",
   "machine", "cq config host", ("Protected paths", "Paths a sync never overwrites."),
   ("Caminhos protegidos", "Caminhos que a sincronização nunca sobrescreve."))
_k("shared.workHost.minFreeGb", "integer", WORK_HOST["minFreeGb"], "worktrees", "machine",
   "cq config host", ("Minimum free disk (GB)", "The host must keep this much disk free."),
   ("Disco livre mínimo (GB)", "O host precisa manter este espaço livre."), minimum=0)
_k("shared.workspace.vscode", "boolean", False, "workspace", "project",
   "cq deploy, cq doctor",
   ("VS Code workspace settings",
    "Seed .vscode/settings.json with the search and request settings that keep long flows running."),
   ("Configurações do workspace do VS Code",
    "Semeia .vscode/settings.json com as configurações de busca e de requisições que mantêm "
    "fluxos longos rodando."))

# — Autonomy and orchestration —
_k("shared.autonomy.runAloneUpTo", "enum", AUTONOMY["runAloneUpTo"], "autonomy", "either",
   "/quenching-specs execute, orchestrate",
   ("Run alone up to", "The highest spec complexity built without stopping for a human."),
   ("Rodar sozinho até", "A maior complexidade de spec construída sem parar para uma pessoa."),
   choices=list(COMPLEXITY))
_k("shared.autonomy.merge", "enum", AUTONOMY["merge"], "autonomy", "either",
   "/quenching-specs conclude, orchestrate",
   ("Merge policy", "Which PRs are merged without asking."),
   ("Política de merge", "Quais PRs são mesclados sem perguntar."), choices=list(MERGE))
_k("shared.autonomy.maxWorkers", "integer", AUTONOMY["maxWorkers"], "autonomy", "either",
   "/quenching-specs orchestrate", ("Parallel workers", "Specs built at the same time."),
   ("Workers em paralelo", "Specs construídas ao mesmo tempo."), minimum=1, maximum=8)
_k("shared.autonomy.maxLaunches", "integer", AUTONOMY["maxLaunches"], "autonomy", "either",
   "/quenching-specs orchestrate, autopilot",
   ("Agent launches per run", "Sub-agent launches one run may spend."),
   ("Lançamentos por execução", "Quantos sub-agentes uma execução pode lançar."), minimum=1)
_k("shared.autonomy.livenessMinutes", "integer", AUTONOMY["livenessMinutes"], "autonomy",
   "either", "/quenching-specs orchestrate",
   ("Worker liveness (minutes)", "Silence after which a worker is checked on."),
   ("Vida do worker (minutos)", "Silêncio depois do qual um worker é verificado."), minimum=1)
_k("shared.autonomy.claimMinutes", "integer", AUTONOMY["claimMinutes"], "autonomy", "either",
   "cq specs claim",
   ("Spec claim validity (minutes)", "How long a build's reservation of a spec lasts unrenewed."),
   ("Validade da reserva (minutos)", "Quanto dura a reserva de uma spec sem renovação."),
   minimum=1)
_k("shared.autonomy.executeVia", "enum", AUTONOMY["executeVia"], "autonomy", "either",
   "/quenching-specs execute",
   ("Execute via", "session: a single-spec execute runs in the main session; runner: it launches "
    "the spec-runner and relays its report."),
   ("Execute via", "session: o execute de spec única roda na sessão principal; runner: lança o "
    "spec-runner e repassa o relatório dele."), choices=list(EXECUTE_VIA))
_k("shared.contextBudgets.main", "integer", BUDGETS["main"], "autonomy", "machine",
   "cq components session context", ("Main session budget", "Tokens the main session plans around."),
   ("Orçamento da sessão principal", "Tokens que a sessão principal considera."), minimum=1)
_k("shared.contextBudgets.worker", "integer", BUDGETS["worker"], "autonomy", "machine",
   "cq components session context", ("Worker budget", "A size estimate for one worker, never a limit."),
   ("Orçamento do worker", "Estimativa de tamanho de um worker, nunca um limite."), minimum=1)
_k("shared.contextBudgets.conductor", "integer", BUDGETS["conductor"], "autonomy", "machine",
   "cq components session context", ("Conductor budget", "Tokens the orchestrating session plans around."),
   ("Orçamento do condutor", "Tokens que a sessão que orquestra considera."), minimum=1)
_k("shared.ci.enforce", "enum", CI["enforce"], "git", "project",
   "cq git pr merge, /release, the autopilot and the orchestrator",
   ("Require green CI", "required: every check green; when-present: a PR with no check may merge; "
    "off: also with checks pending. A red check never merges, and a relaxed value needs the "
    "gate record of the PR's head, green (written by verify_repo.sh)."),
   ("Exigir CI verde", "required: todo check verde; when-present: PR sem check pode mergear; "
    "off: também com checks pendentes. Check vermelho nunca mergeia, e um valor relaxado exige "
    "o registro do gate da cabeça do PR, verde (gravado pelo verify_repo.sh)."), choices=list(CI_ENFORCE))
_k("shared.ci.integrationEnforce", "enum", None, "git", "project",
   "cq git pr merge, for a PR whose base is shared.git.integrationBranch",
   ("Require green CI into integration", "enforce for a PR into the integration branch, whose "
    "gate record may be affected; unset inherits shared.ci.enforce. A PR into the primary "
    "always follows shared.ci.enforce and a full record."),
   ("Exigir CI verde na integração", "enforce para PR contra a branch de integração, cujo "
    "registro do gate pode ser affected; ausente herda shared.ci.enforce. PR para a primária "
    "segue sempre shared.ci.enforce e registro full."), choices=list(CI_ENFORCE))
_k("shared.git.integrationBranch", "string", None, "git", "project",
   "cq git base and every caller of the base chain",
   ("Integration branch", "Declared: every spec is cut from it and opens its PR against it, and "
    "only /quenching-git promote carries it to the primary. Unset: the trunk flow."),
   ("Branch de integração", "Declarada: toda spec é cortada dela e abre PR contra ela, e só o "
    "/quenching-git promote a leva à primária. Ausente: o fluxo trunk."))
_k("shared.git.releaseBranch", "string", None, "git", "project",
   "cq git base, cq specs release and /quenching-git promote",
   ("Primary branch", "Where a release lands; unset: origin/HEAD, then init.defaultBranch, then "
    "main. Must differ from the integration branch."),
   ("Branch primária", "Onde o release fica; ausente: origin/HEAD, depois init.defaultBranch, "
    "depois main. Deve diferir da branch de integração."))
_k("shared.git.promotion", "enum", "merge", "git", "project",
   "cq git base, cq git inventory, cq git promotion-branch, /quenching-git promote and the "
   "guard-shell hook",
   ("Promotion to the primary", "merge: /quenching-git promote merges the whole integration "
    "branch into the primary; selective: it cherry-picks only the chosen specs onto a promotion "
    "branch cut from the primary. selective needs shared.git.integrationBranch."),
   ("Promoção para a primária", "merge: o /quenching-git promote leva a branch de integração "
    "inteira à primária por merge; selective: aplica por cherry-pick só as specs escolhidas numa "
    "branch de promoção cortada da primária. selective exige shared.git.integrationBranch."),
   choices=["merge", "selective"])
_k("shared.git.generated", "strings", None, "git", "project", "cq git promotion-branch",
   ("Generated files", "Globs of files a command regenerates; a selective promotion keeps the "
    "branch's version on a conflict there and regenerates them in the same commit. Unset: "
    "nothing is regenerated."),
   ("Arquivos gerados", "Globs de arquivos que um comando regenera; a promoção seletiva fica com "
    "a versão da branch num conflito neles e os regenera no mesmo commit. Ausente: nada é "
    "regenerado."))
_k("shared.git.regenerate", "string", None, "git", "project", "cq git promotion-branch",
   ("Regenerate command", "The command that rewrites shared.git.generated, run without a shell "
    "at the repository root, with a timeout, by a selective promotion. Unset: nothing runs."),
   ("Comando de regeneração", "O comando que reescreve shared.git.generated, rodado sem shell na "
    "raiz do repositório, com timeout, pela promoção seletiva. Ausente: nada roda."))
_k("shared.git.hotfix", "object", None, "git", "project", "cq git hotfix-checks",
   ("Hotfix preflight", "Object with `preflight`, a list of `{paths, run}`: when a hotfix touches "
    "a `paths` glob, its `run` command is announced to the agent before the PR to the primary; "
    "`cq` never executes it. Unset: nothing is announced."),
   ("Preflight do hotfix", "Objeto com `preflight`, uma lista de `{paths, run}`: quando um hotfix "
    "toca um glob de `paths`, o comando `run` é anunciado ao agente antes do PR para a primária; o "
    "`cq` nunca o executa. Ausente: nada é anunciado."))
_k("shared.git.branchNaming", "enum", "plan", "git", "project",
   "cq git conventions, read by every git flow",
   ("Branch naming convention", "plan: plan/<id>-<handle>; semantic: <type>/<id>-<handle> branches, "
    "<type>(<scope>): commit subjects and PR titles. A shared.gitConventions directive still wins."),
   ("Convenção de nome de branch", "plan: plan/<id>-<handle>; semantic: branches <tipo>/<id>-<handle>, "
    "assuntos de commit e títulos de PR <tipo>(<escopo>):. Uma diretiva de shared.gitConventions "
    "ainda vence."),
   choices=["plan", "semantic"])
_k("shared.git.branchPattern", "string", None, "git", "project", "the guard-shell hook",
   ("Branch name pattern", "Regex a new branch name must match; the guard-shell hook warns on a "
    "branch created outside it. Unset: nothing is judged."),
   ("Padrão de nome de branch", "Regex que o nome de uma branch nova precisa casar; o hook "
    "guard-shell avisa sobre branch criada fora dela. Ausente: nada é julgado."))
_k("shared.git.subjectPatterns", "strings", None, "git", "project", "the commit-msg githook",
   ("Commit subject patterns", "Regexes a commit subject must match at least one of; the shipped "
    "commit-msg hook then also refuses a plan/ subject naming another branch and an agent "
    "co-authorship trailer. Unset: nothing is judged."),
   ("Padrões de assunto de commit", "Regexes das quais o assunto do commit precisa casar ao menos "
    "uma; o hook commit-msg enviado recusa então também um assunto plan/ de outra branch e um "
    "trailer de coautoria de agente. Ausente: nada é julgado."))
_k("shared.git.worktreeGuard", "boolean", False, "git", "project", "the guard-shell hook",
   ("Refuse worktrees outside the slot pool", "The guard-shell hook denies a raw `git worktree "
    "add` whose destination is not a `<repo>-slot-N` of this repository, and any `--detach`, and "
    "the OpenCode guard refuses the native `worktree_create` tool when the plugin is installed "
    "(no OpenCode permission key refuses it); without the key they only warn. It also denies "
    "a `git switch` or `git checkout` that moves the primary checkout off its branch."),
   ("Recusar worktree fora do pool de slots", "O hook guard-shell nega um `git worktree add` cru "
    "cujo destino não é um `<repo>-slot-N` deste repositório, e todo `--detach`, e o guard do "
    "OpenCode recusa a ferramenta nativa `worktree_create` quando o plugin está instalado "
    "(nenhuma chave de permissão do OpenCode a recusa); sem a chave, só avisam. Nega também "
    "um `git switch` ou `git checkout` que troque a branch do checkout principal."))
_k("shared.git.protectBranches", "boolean", False, "git", "project",
   "the pre-commit and pre-push githooks",
   ("Protect long-lived branches", "The shipped hooks refuse a direct commit on the integration, "
    "release and spec store branches, and a push updating the integration or release branch; "
    "QUENCHING_RELEASE=1 lets the release through on the release branch."),
   ("Proteger branches longas", "Os hooks enviados recusam commit direto nas branches de "
    "integração, release e do store de specs, e push que atualize a integração ou a release; "
    "QUENCHING_RELEASE=1 libera o release na branch de release."))
_k("shared.git.testRequired", "object", None, "git", "project", "the commit-msg githook",
   ("Require a test beside the code", "Object with `code` and `tests` (glob lists) and `mode` "
    "(`warn`, the default, or `block`). On a plan/ branch, the shipped commit-msg hook judges a "
    "task commit whose staged files touch a `code` glob and no `tests` glob: `warn` prints the "
    "remediation, `block` refuses. Unset: nothing is judged."),
   ("Exigir teste junto do código", "Objeto com `code` e `tests` (listas de globs) e `mode` "
    "(`warn`, o padrão, ou `block`). Num ramo plan/, o hook commit-msg enviado julga o commit de "
    "task cujo staged toca um glob de `code` e nenhum de `tests`: `warn` imprime a remediação, "
    "`block` recusa. Ausente: nada é julgado."))
# — Skills and components —
_k("shared.components.usageWindowDays", "integer", 60, "components", "either",
   "cq components status",
   ("Skill usage window (days)", "A skill no session invoked in this many days and no body cites "
    "is listed as unused: a candidate to retire, for a human to decide."),
   ("Janela de uso das skills (dias)", "Uma skill que nenhuma sessão invocou neste número de dias e "
    "que nenhum corpo cita aparece como sem uso: candidata a aposentar, para uma pessoa decidir."),
   minimum=1)
# — Prompt cache (the quenching-cache bar) —
_k("shared.cache.rebuildLimitUsd", "number", CACHE_BAR["rebuildLimitUsd"], "cache", "either",
   "quenching-cache plugin",
   ("Rebuild limit (USD)", "Above this rebuild cost an expired chat turns red and suggests a handoff."),
   ("Limite de reconstrução (USD)", "Acima deste custo de reconstrução o chat expirado fica vermelho e sugere um handoff."),
   minimum=0)
_k("shared.cache.warnMinutes", "integer", CACHE_BAR["warnMinutes"], "cache", "either",
   "quenching-cache plugin",
   ("Warning time (minutes)", "How early the 1-hour cache turns yellow before it expires."),
   ("Aviso (minutos)", "Quanto antes de expirar o cache de 1 hora fica amarelo."), minimum=1)
_k("shared.cache.ttlMinutes", "enum", CACHE_BAR["ttlMinutes"], "cache", "machine",
   "quenching-cache plugin",
   ("Cache lifetime", "auto follows each reply's cache write; 5 or 60 force it."),
   ("Duração do cache", "auto segue a escrita de cache de cada resposta; 5 ou 60 a forçam."),
   choices=list(TTL_CHOICES))
_k("shared.cache.costStyle", "enum", CACHE_BAR["costStyle"], "cache", "either",
   "quenching-cache plugin",
   ("Show cost as", "dollars at list price, or times more than a normal message."),
   ("Mostrar custo como", "dólares a preço de tabela, ou quantas vezes mais que uma mensagem normal."),
   choices=list(COST_STYLES))
_k("shared.cache.autoCompactMinutes", "integer", CACHE_BAR["autoCompactMinutes"], "cache", "machine",
   "quenching-cache plugin (OpenCode)",
   ("Auto-compact lead (minutes)", "How early before a 1-hour cache expires an idle chat is compacted; 0 turns it off."),
   ("Compactação automática (minutos)", "Quanto antes de expirar o cache de 1 hora um chat ocioso é compactado; 0 desliga."),
   minimum=0)
_k("shared.cache.autoCompactMinTokens", "integer", CACHE_BAR["autoCompactMinTokens"], "cache", "either",
   "quenching-cache plugin (OpenCode)",
   ("Auto-compact minimum (tokens)", "A chat smaller than this is never compacted automatically."),
   ("Mínimo para compactar (tokens)", "Um chat menor que isto nunca é compactado automaticamente."),
   minimum=0)
# — Subscription quota (the quenching-quota band) —
_k("shared.quota.warnPercent", "integer", QUOTA_BAR["warnPercent"], "quota", "either",
   "quenching-quota plugin",
   ("Warning level (%)", "From this usage of the 5-hour or weekly window the band turns yellow."),
   ("Nível de aviso (%)", "A partir deste uso da janela de 5 horas ou semanal a faixa fica amarela."),
   minimum=1, maximum=100)
_k("shared.quota.dangerPercent", "integer", QUOTA_BAR["dangerPercent"], "quota", "either",
   "quenching-quota plugin",
   ("Danger level (%)", "From this usage of either window the band turns red."),
   ("Nível crítico (%)", "A partir deste uso de qualquer janela a faixa fica vermelha."),
   minimum=1, maximum=100)
_k("shared.quota.intervalSeconds", "integer", QUOTA_BAR["intervalSeconds"], "quota", "machine",
   "quenching-quota plugin",
   ("Refresh interval (seconds)", "How long one usage reading is reused; never below 60."),
   ("Intervalo de leitura (segundos)", "Por quanto tempo uma leitura de uso é reaproveitada; nunca abaixo de 60."),
   minimum=MIN_INTERVAL_SECONDS)
_k("shared.quota.showSonnet", "boolean", QUOTA_BAR["showSonnet"], "quota", "either",
   "quenching-quota plugin",
   ("Show per-model weeks", "The detail also lists the Sonnet and Opus weekly windows when they come."),
   ("Mostrar semanas por modelo", "O detalhe também lista as janelas semanais do Sonnet e do Opus quando vierem."))
_k("shared.hooks", "object", {}, "autonomy", "project", "the command that owns the event",
   ("Hooks", "Commands run on flow events; edit in the file."),
   ("Hooks", "Comandos executados em eventos do fluxo; edite no arquivo."))
_k("shared.profiles", "object", None, "autonomy", "project", "cq deploy",
   ("Installed profiles", "Which fronts are installed; edit in the file."),
   ("Perfis instalados", "Quais frentes estão instaladas; edite no arquivo."))

# — Specs and cards —
_k("backend", "enum", "git", "specs", "project", "store selection",
   ("Spec store", "Where specs live: the quenching branch, or a deprecated tracker."),
   ("Armazenamento das specs", "Onde as specs ficam: a branch quenching, ou um tracker obsoleto."),
   choices=["git", "github", "azure-boards"])
_k("specs.card", "object", None, "specs", "project", "the card layer",
   ("Card provider", "The tracker card beside each spec; edit in the file."),
   ("Provedor de card", "O card no tracker ao lado de cada spec; edite no arquivo."))
_k("specs.cardAt", "enum", None, "specs", "project", "the card layer",
   ("Card created at", "When the card is created."), ("Card criado em", "Quando o card é criado."),
   choices=["capture"])
_k("specs.artifactLanguage", "string", None, "specs", "project", "cq specs",
   ("Artifact language", "The language spec documents are written in."),
   ("Idioma dos artefatos", "O idioma em que as specs são escritas."))
_k("specs.estimate.writeOnly", "paths", [], "specs", "project", "cq specs estimate",
   ("Write-only paths", "Generated or tool-edited paths the estimate lists but never counts."),
   ("Caminhos só de escrita", "Caminhos gerados ou editados por ferramenta que a estimativa lista e não conta."))
_k("specs.release.testCost", "object", None, "specs", "project", "cq specs test-cost",
   ("Test-cost gate", "The estimator, the optional actual-cost reader, the total threshold and "
                      "its currency, run before a release; edit in the file."),
   ("Trava de custo dos testes", "O estimador, o leitor opcional do custo real, o limite total "
                                 "e a moeda, rodados antes de um release; edite no arquivo."))
_k("specs.release.testIndex", "string", None, "specs", "project", "cq specs test-cost",
   ("Test index", "Repo-relative path, with {id}, of the file listing one spec's tests."),
   ("Índice de testes", "Caminho no repositório, com {id}, do arquivo que lista os testes de "
                        "uma spec."))
_k("specs.release.maxAgeDays", "integer", None, "specs", "project", "cq specs flow, context, doctor",
   ("Max age on integration", "Days a done spec may wait on the integration branch before the "
                              "alert; absent, no alert."),
   ("Idade máxima na integração", "Dias que uma spec pronta pode esperar na integração antes do "
                                  "alerta; ausente, sem alerta."), minimum=1)
_k("specs.release.cadence", "object", None, "specs", "project", "cq specs flow, context",
   ("Release cadence", "`{days, anchor}`: a release is due every `days` days from the `anchor` "
                       "date; a reminder, never a release. Edit in the file."),
   ("Cadência do release", "`{days, anchor}`: um release é esperado a cada `days` dias desde a "
                           "data `anchor`; lembrete, nunca um release. Edite no arquivo."))
_k("specs.release.window", "object", None, "specs", "project",
   "cq git window show, open, check, pr merge",
   ("Release window", "`open` and `close`: the commands the release flow announces, never run by "
                      "cq; `ignore`: globs of shared files the window does not compare. Edit in "
                      "the file."),
   ("Janela do release", "`open` e `close`: os comandos que o flow do release anuncia, nunca "
                         "executados pelo cq; `ignore`: globs dos arquivos compartilhados que a "
                         "janela não compara. Edite no arquivo."))
_k("specs.release.executorRoot", "string", None, "specs", "project", "cq git release status",
   ("Release executor folder", "Repo-relative path, with {id}, where the release flow writes the "
                               "executor of the consolidated tests."),
   ("Pasta do executor do release", "Caminho no repositório, com {id}, onde o flow do release "
                                    "grava o executor dos testes consolidados."))
_k("specs.release.run", "string", None, "specs", "project", "cq git release status",
   ("Release test command", "The command the release flow announces to run the executor; cq never "
                            "runs it."),
   ("Comando dos testes do release", "O comando que o flow do release anuncia para rodar o "
                                     "executor; o cq nunca o executa."))
_k("specs.release.publish", "boolean", None, "specs", "project", "cq git release status",
   ("Publish stage", "Whether a release writes the changelog entry and the tag; absent, only "
                     "when CHANGELOG.md exists."),
   ("Estágio publicar", "Se um release grava a entrada do changelog e a tag; ausente, só quando "
                        "o CHANGELOG.md existe."))
_k("specs.release.workItemType", "string", None, "specs", "project", "cq git release status",
   ("Release spec type", "The work item type of the release spec; absent, the target's default."),
   ("Tipo da spec de release", "O tipo de item de trabalho da spec de release; ausente, o padrão "
                               "do alvo."))
for _name, _en, _pt in (
        ("azureStates", "Azure states", "Estados do Azure"),
        ("azurePlacement", "Azure placement", "Posicionamento no Azure"),
        ("azureColumns", "Azure columns", "Colunas do Azure"),
        ("subjects", "Subjects", "Assuntos"),
        ("tagCatalog", "Tag catalog", "Catálogo de tags"),
        ("workItemTypes", "Work item types", "Tipos de item de trabalho"),
        ("people", "People", "Pessoas"),
        ("teams", "Teams", "Times"),
        ("areas", "Areas", "Áreas"),
        ("milestones", "Milestones", "Marcos"),
        ("classesOfService", "Classes of service", "Classes de serviço"),
        ("flow", "Flow and forecast", "Fluxo e previsão"),
        ("rolePolicy", "Role policy", "Política de papéis"),
        ("okrs", "Objectives", "Objetivos"),
        ("projects", "Projects", "Projetos")):
    _k(f"specs.{_name}", "object", None, "specs", "project", "cq specs",
       (_en, "A structured catalog; edit in the file."),
       (_pt, "Um catálogo estruturado; edite no arquivo."))

# — Git and PR —
for _name, _en, _pt in (
        ("commitSubject", "Commit subject", "Assunto do commit"),
        ("branchName", "Branch name", "Nome da branch"),
        ("prTitle", "PR title", "Título do PR"),
        ("prBody", "PR body", "Corpo do PR"),
        ("mergeSubject", "Merge subject", "Assunto do merge")):
    _k(f"shared.gitConventions.{_name}", "prose", None, "git", "project", "cq git conventions",
       (_en, "A prose directive the git pillar follows, never a template."),
       (_pt, "Uma diretiva em prosa que o pilar git segue, nunca um template."))
for _name in ("autopilot", "improve", "develop", "execute", "review"):
    _k(f"shared.guidance.{_name}", "prose", None, "specs", "project",
       "/quenching-specs autopilot" if _name == "autopilot" else "declared, not yet read",
       (f"Guidance: {_name}", "The project's focus and cautions for this flow, in prose; never widens a grant."),
       (f"Contexto: {_name}", "O foco e os cuidados do projeto para este fluxo, em prosa; nunca amplia grant."))
_k("shared.gitIdentity.allowedEmails", "strings", None, "git", "project",
   "cq git commit, the identity gate",
   ("Allowed emails", "Who may author or commit here: exact addresses or patterns."),
   ("E-mails permitidos", "Quem pode ser autor ou committer aqui: endereços ou padrões."))
_k("shared.denylistFile", "string", None, "git", "private",
   "the specs store writes and sync, cq security leak",
   ("Private denylist", "File outside the repository with the terms, one regex per line, that must "
                        "never reach the spec store, a commit or a push."),
   ("Lista privada de termos", "Arquivo fora do repositório com os termos, uma expressão regular por "
                               "linha, que nunca podem chegar ao store de specs, a um commit ou a um "
                               "push."),
   pattern=r"(?:~|/|[A-Za-z]:[\\/]).*", example="~/.config/quenching/denylist-<project>.txt")
_k("delivery.provider", "string", None, "git", "project", "the delivery front",
   ("Delivery provider", "The CI provider, declared explicitly."),
   ("Provedor de entrega", "O provedor de CI, declarado explicitamente."))

# — Proof and tests —
_k("proof.proofRoot", "string", "tests", "proof", "project", "cq proof",
   ("Proof root", "Where the tests live."), ("Raiz da prova", "Onde ficam os testes."))
_k("proof.measuredRoots", "paths", [], "proof", "project", "cq proof",
   ("Measured roots", "Source roots the coverage is measured over."),
   ("Raízes medidas", "Raízes de código sobre as quais a cobertura é medida."))
_k("proof.proofExclusions", "paths", [], "proof", "project", "cq proof",
   ("Proof exclusions", "Paths the proof does not measure."),
   ("Exclusões da prova", "Caminhos que a prova não mede."))
_k("proof.ratchetPath", "string", None, "proof", "project", "cq proof",
   ("Ratchet file", "Where the coverage ratchet is stored."),
   ("Arquivo da catraca", "Onde a catraca de cobertura fica."))
_k("proof.layers", "object", None, "proof", "project", "cq proof",
   ("Proof layers", "The declared test layers; edit in the file."),
   ("Camadas de prova", "As camadas de teste declaradas; edite no arquivo."))
_k("proof.cost", "object", None, "proof", "project", "cq proof",
   ("Test cost contract", "The test suite's cost budget; edit in the file."),
   ("Contrato de custo dos testes", "O orçamento de custo da suíte; edite no arquivo."))

# — Operations —
_k("ops.opsRoot", "string", None, "ops", "project", "cq ops",
   ("Ops root", "Where the operational entry points live."),
   ("Raiz de operações", "Onde ficam os pontos de entrada operacionais."))
_k("ops.router", "string", None, "ops", "project", "cq ops",
   ("Ops router", "The router file of the operational commands."),
   ("Roteador de operações", "O arquivo roteador dos comandos operacionais."))
_k("ops.registry", "string", None, "ops", "project", "cq ops registry",
   ("Ops registry", "The registry of operational commands."),
   ("Registro de operações", "O registro dos comandos operacionais."))

_k("shared.mcp", "object", None, "ops", "project", "cq deploy",
   ("MCP registration", "Overrides the mount and the Python prefix of the MCP server deploy always registers; edit in the file."),
   ("Registro do MCP", "Sobrescreve o mount e o prefixo de Python do servidor MCP que o deploy sempre registra; edite no arquivo."))

_k("shared.dispatch", "object", None, "ops", "project", "cq deploy",
   ("Hook dispatcher", "The PreToolUse timeout of the hook dispatcher and the repository's own hook bodies it runs in the same process (PreToolUse, PostToolUse, SessionStart, Stop or SubagentStop), each with an optional `if` list of permission rules; edit in the file."),
   ("Despachante de hooks", "O timeout do PreToolUse do despachante de hooks e os corpos de hook do próprio repositório que ele roda no mesmo processo, cada um com uma lista `if` opcional de regras de permissão; edite no arquivo."))

_k("shared.opencodeModels", "object", None, "ops", "project", "cq deploy",
   ("OpenCode model pins", "Maps each source model band (`opus`, `sonnet`) to the host's `providerID/modelID`; cq deploy writes it as `model:` in `.opencode/agents/` so a worker does not inherit the caller's model, and warns when a band has no entry. Edit in the file."),
   ("Pins de modelo no OpenCode", "Mapeia cada faixa de modelo da fonte (`opus`, `sonnet`) para o `providerID/modelID` do host; o cq deploy escreve como `model:` em `.opencode/agents/` para o worker não herdar o modelo do chamador, e avisa quando uma faixa não tem entrada. Edite no arquivo."))

_k("shared.projections", "strings", [], "ops", "project", "cq deploy",
   ("Client projections", "The client file families cq deploy writes from the same source; `github` writes `.github/agents/`, `.github/instructions/` and `.github/workflows/copilot-setup-steps.yml`, and seeds `REVIEW.md`."),
   ("Projeções por cliente", "As famílias de arquivos por cliente que o cq deploy escreve da mesma fonte; `github` escreve `.github/agents/`, `.github/instructions/` e `.github/workflows/copilot-setup-steps.yml`, e semeia o `REVIEW.md`."))

_k("shared.evalGrader.harness", "string", "gateway", "proof", "either", "scripts/run_evals.py, command-eval",
   ("Eval grader harness", "The harness that grades evaluation runs: a profile name such as `claude`, `opencode` or `gateway`."),
   ("Harness do avaliador", "O harness que dá nota às avaliações: nome de um perfil, como `claude`, `opencode` ou `gateway`."))
_k("shared.evalGrader.model", "string", "system.ai.deepseek-v4-1-flash-1017", "proof", "either",
   "scripts/run_evals.py, command-eval",
   ("Eval grader model", "The grader's model; on OpenCode `providerID/modelID`, optionally with `#variant`."),
   ("Modelo do avaliador", "O modelo do avaliador; no OpenCode `providerID/modelID`, com `#variante` opcional."))
_k("shared.evalGrader.effort", "string", None, "proof", "either", "scripts/run_evals.py, command-eval",
   ("Eval grader effort", "The grader's effort, in the harness's own terms (claude `--effort`, OpenCode variant)."),
   ("Esforço do avaliador", "O esforço do avaliador, nos termos do harness (`--effort` do claude, variante do OpenCode)."))
_k("shared.evalHostFallback", "boolean", True, "proof", "either", "scripts/run_evals.py",
   ("Eval host fallback", "When the container cannot run (no image or no credential), run the arms on the host with broad permission; false refuses instead."),
   ("Queda para o host", "Quando o contêiner não pode rodar (sem imagem ou credencial), os braços rodam no host com permissão ampla; false recusa."))

# — Knowledge —
_k("shared.okfValidate.warnAsError", "boolean", False, "knowledge", "either",
   "cq knowledge validate", ("Warnings fail validation", "Treat knowledge warnings as errors."),
   ("Avisos reprovam", "Tratar avisos do conhecimento como erros."))
_k("shared.okfValidate.ignoreGlobs", "strings", [], "knowledge", "either",
   "cq knowledge validate", ("Ignored globs", "Paths the knowledge validation skips."),
   ("Globs ignorados", "Caminhos que a validação do conhecimento pula."))

# — Project portal —
_k("shared.portal.brand.logo", "string", None, "portal", "project", "cq portal serve",
   ("Portal logo", "Repo-relative path of an SVG or PNG of up to 256 KB, drawn for a dark "
                   "background; without it the portal shows the name."),
   ("Logo do portal", "Caminho no repositório de um SVG ou PNG de até 256 KB, desenhado para fundo "
                      "escuro; sem ele o portal mostra o nome."))
_k("shared.portal.brand.name", "string", None, "portal", "project", "cq portal serve",
   ("Portal name", "The name the portal shows and the logo's alternative text; without it, the "
                   "project folder."),
   ("Nome no portal", "O nome que o portal mostra e o texto alternativo da logo; sem ele, a pasta "
                      "do projeto."))
_k("shared.portal.brand.accent", "string", None, "portal", "project", "cq portal serve",
   ("Portal accent color", "`#rrggbb`: the main action and what waits for a person; the portal "
                           "picks the text color over it. Without it, the default blue."),
   ("Cor de destaque do portal", "`#rrggbb`: a ação principal e o que espera uma pessoa; o portal "
                                 "escolhe a cor do texto sobre ela. Sem ela, o azul padrão."),
   pattern=r"#[0-9a-fA-F]{6}", example="#2456d6")

REGISTRY: dict[str, dict] = {entry["key"]: entry for entry in _ENTRIES}


def entry(key: str) -> dict | None:
    return REGISTRY.get(key)


def registry_leaves(document: dict) -> list[tuple[str, object]]:
    """`(key, value)` for every leaf of a layer document, cut at registry granularity: a registry
    key is a leaf even when its value is an object (a catalog), and anything the registry does not
    know is a leaf at the deepest path that holds a non-object."""
    out: list[tuple[str, object]] = []

    pending = list(reversed(document.items()))   # a stack: a document nests past the recursion limit
    while pending:
        prefix, value = pending.pop()
        if prefix in REGISTRY or not isinstance(value, dict) or not value:
            out.append((prefix, value))
            continue
        pending.extend((f"{prefix}.{name}" if prefix else name, sub)
                       for name, sub in reversed(value.items()))
    return out


def scope_of(key: str) -> str | None:
    """The scope of `key`, or of the catalog that holds it; None for a key the registry lacks."""
    parts = key.split(".")
    for n in range(len(parts), 0, -1):
        found = REGISTRY.get(".".join(parts[:n]))
        if found:
            return found["scope"]
    return None


def unknown_leaves(document: dict) -> list[str]:
    """Dotted leaves inside the known namespaces of a repository document that nothing reads.

    A leaf is read when the registry knows it or a catalog above it, when it sits under one of
    the keys `cq specs` reads from its merged `shared`+`specs` view, or under `specs.store`.
    Top-level keys are left to `unknownKeys`, which the envelope already reports."""
    from quenching.common.config import NAMESPACES
    from quenching.specs.config import (BRANCH_CONFIG_KEYS, CONFIG_KEYS,   # deferred: specs
                                        REMOVED_KEYS)                    # imports config

    # A removed key (spec 2613) is `doctor`'s own `sp-iterations-removed`, never a second finding.
    merged = (set(CONFIG_KEYS) - {"backend"}) | set(BRANCH_CONFIG_KEYS) | set(REMOVED_KEYS)
    out: list[str] = []
    for name in NAMESPACES:
        block = document.get(name)
        if not isinstance(block, dict):
            continue
        for key, _ in registry_leaves({name: block}):
            first = key.split(".")[1] if "." in key else None
            if (scope_of(key) is not None
                    or any(known.startswith(key + ".") for known in REGISTRY)
                    or (name in ("shared", "specs") and first in merged)
                    or (name == "specs" and first == "store")):
                continue
            out.append(key)
    return sorted(printable(key) for key in out)


def local_decision(key: str, project_declares: bool) -> tuple[bool, str | None]:
    """Whether a local-layer `key` applies, and why not when it does not."""
    scope = scope_of(key)
    if scope is None:
        return False, f"{key} is not a known key"
    if scope == "project":
        return False, f"{key} is a project key; the local layer cannot set it"
    if scope == "either" and project_declares:
        return False, None
    return True, None


def path_of(key: str) -> tuple[str, ...]:
    """`shared.autonomy.maxWorkers` → `("shared", "autonomy", "maxWorkers")`; `backend` stays
    top-level."""
    return tuple(key.split("."))


def validate(key: str, value) -> tuple[object, str | None]:
    """`(value, None)` when `value` fits `key`'s declared type, else `(None, reason)`."""
    spec = REGISTRY.get(key)
    if spec is None:
        return None, f"unknown key: {key}"
    if not spec["editable"]:
        return None, f"{key} is a structured catalog; edit it in the file"
    kind = spec["type"]
    if kind in ("integer", "number"):
        ok = isinstance(value, int) if kind == "integer" else isinstance(value, (int, float))
        if not ok or isinstance(value, bool):
            return None, f"{key} takes {'an integer' if kind == 'integer' else 'a number'}"
        if "minimum" in spec and value < spec["minimum"]:
            return None, f"{key} is at least {spec['minimum']}"
        if "maximum" in spec and value > spec["maximum"]:
            return None, f"{key} is at most {spec['maximum']}"
    elif kind == "boolean" and not isinstance(value, bool):
        return None, f"{key} takes true or false"
    elif kind == "enum" and value not in spec["choices"]:
        return None, f"{key} is one of: {', '.join(spec['choices'])}"
    elif kind in ("string", "prose") and not (isinstance(value, str) and value.strip()):
        return None, f"{key} takes a non-empty string"
    elif "pattern" in spec and not re.fullmatch(spec["pattern"], value):
        return None, f"{key} takes a value like {spec['example']}"
    elif kind in ("paths", "strings") and not (
            isinstance(value, list) and all(isinstance(i, str) and i for i in value)):
        return None, f"{key} takes a list of non-empty strings"
    return value, None


def schema() -> dict:
    """The registry as `cq config schema --json` prints it."""
    return {"scopes": list(SCOPES),
            "categories": [{"id": cid, "title": {"en": en, "pt-BR": pt}}
                           for cid, en, pt in CATEGORIES],
            "keys": [dict(e) for e in _ENTRIES]}
