/**
 * Leitura de um comando de shell, portada de `guard-shell.py`: a passagem que tira comentários e
 * corpos de heredoc, o tokenizador (o `shlex` posix com pontuação), os segmentos e as chamadas
 * `git`/`gh`. Puro: não lê disco nem inicia processo.
 */
import { basename, isAbsolute, join } from "node:path"
import { homedir } from "node:os"

export const ASSIGNMENT = /^[A-Za-z_][A-Za-z0-9_]*=/
const HEREDOC = /<<-?[ \t]*(\\?)(['"]?)([A-Za-z_][A-Za-z0-9_]*)\2/y // o fallback de `heredocAt`
const METACHARACTERS = " \t\n;&|<>()" // o que termina a palavra do delimitador no bash
const PREFIXES = ["then", "do", "else", "elif", "if", "!", "{", "time", "sudo", "env", "nohup",
  "command", "exec", "while", "until"]
// Os programas entre eles, com o `timeout`: lidos também quando chamados por caminho ou como `.exe`.
const WRAPPERS = ["time", "sudo", "env", "nohup", "command", "timeout"]
/** Representa o CR que o `\` escapa na leitura separada: não é espaço. */
export const CR_MARK = "\x01"
export const SEPARATORS = ";&|()\n"
const PUNCTUATION = new Set(SEPARATORS + "<>")
const GLOBAL_VALUE_OPTIONS = ["-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix",
  "--config-env"]

const ANSI_ESCAPES: Record<string, string> = {
  a: "\x07", b: "\b", e: "\x1b", E: "\x1b", f: "\f", n: "\n", r: CR_MARK, t: "\t", v: "\v", "\\": "\\", "'": "'", '"': '"', "?": "?",
}

/**
 * `[fim, palavra]` do `$'...'` em `position` como o bash o expande num delimitador: `\n`, `\t`, `\'`,
 * octal, `\x`, `\u`, `\c` e os outros escapes. O CR escapado é o marcador do CR, que nenhuma linha da
 * leitura `igncr` carrega, então esse corpo não fecha. Null quando nunca fecha.
 */
function ansiWord(command: string, start: number): [number, string] | null {
  let position = start + 2
  let word = ""
  while (position < command.length && command[position] !== "'") {
    const char = command[position]
    if (char !== "\\" || position + 1 >= command.length) {
      word += char
      position += 1
      continue
    }
    const following = command[position + 1]
    position += 2
    if (following in ANSI_ESCAPES) {
      word += ANSI_ESCAPES[following]
    } else if ("01234567".includes(following)) {
      const digits = /^[0-7]{0,2}/.exec(command.slice(position, position + 2))![0]
      word += String.fromCharCode(parseInt(following + digits, 8) & 0xff)
      position += digits.length
    } else if ("xuU".includes(following)) {
      const size = following === "x" ? 2 : following === "u" ? 4 : 8
      const digits = new RegExp(`^[0-9A-Fa-f]{0,${size}}`).exec(command.slice(position, position + size))![0]
      if (digits) {
        word += String.fromCodePoint(Math.min(parseInt(digits, 16), 0x10ffff))
        position += digits.length
      } else {
        word += "\\" + following
      }
    } else if (following === "c" && position < command.length) {
      word += command[position] !== "\\" ? String.fromCharCode(command[position].toUpperCase().charCodeAt(0) ^ 0x40) : "\x1c"
      position += 1
    } else {
      word += "\\" + following
    }
  }
  return position < command.length ? [position + 1, word] : null
}

/**
 * `[fim, delimitador]` do heredoc aberto pelo `<<` em `index`, ou null. O delimitador é a palavra do
 * bash depois da remoção de aspas: até o próximo metacaractere sem aspas; `'...'` literal; `"..."` em
 * que `\` só escapa `\`, `$`, crase, `"` e a quebra de linha; `$'...'` com os escapes expandidos e
 * `$"..."` lido como `"..."`; um `\` sem aspas escapa o caractere seguinte. O marcador do CR colado a
 * ela faz parte dela (`<<EOF\r` fecha em `EOF\r` na leitura do Linux). Uma palavra que começa por
 * dígito não abre nada, então `$((1<<2))` segue aritmética.
 */
function heredocAt(command: string, index: number): [number, string] | null {
  if (!command.startsWith("<<", index) || (index > 0 && command[index - 1] === "<") || command.startsWith("<", index + 2)) {
    return null
  }
  let position = command.startsWith("-", index + 2) ? index + 3 : index + 2
  while (position < command.length && " \t".includes(command[position])) position += 1
  const start = position
  let word = ""
  while (position < command.length && !METACHARACTERS.includes(command[position])) {
    const char = command[position]
    if (char === "\\") {
      if (command.startsWith("\n", position + 1)) {
        position += 2
        continue
      }
      word += command.slice(position + 1, position + 2)
      position += 2
    } else if (command.startsWith("$'", position)) {
      const found = ansiWord(command, position)
      if (found === null) return null
      position = found[0]
      word += found[1]
    } else if (char === "'") {
      const close = command.indexOf("'", position + 1)
      if (close < 0) return null
      word += command.slice(position + 1, close)
      position = close + 1
    } else if (char === '"' || command.startsWith('$"', position)) {
      position += char === '"' ? 1 : 2
      while (position < command.length && command[position] !== '"') {
        if (command[position] === "\\" && position + 1 < command.length) {
          const following = command[position + 1]
          if (following !== "\n") word += "\\$`\"".includes(following) ? following : "\\" + following
          position += 2
        } else {
          word += command[position]
          position += 1
        }
      }
      if (position >= command.length) return null
      position += 1
    } else {
      word += char
      position += 1
    }
  }
  if (position === start || /[0-9]/.test(command[start])) return null
  return [position, word]
}

/**
 * `[fim, delimitador]` da abertura em `index` lida como a palavra do bash com as aspas só tiradas e nada
 * dentro delas desescapado (`"E\\F"` é `E\\F`, `$'EOF'` é `$EOF`): a leitura do delimitador antes de
 * `heredocAt`, mantida como mais uma leitura, já que a palavra que fecha depois da do bash deixa as linhas
 * dela para a leitura extra do texto que o heredoc engoliu.
 */
function plainWordAt(command: string, index: number): [number, string] | null {
  if (!command.startsWith("<<", index) || (index > 0 && command[index - 1] === "<") || command.startsWith("<", index + 2)) {
    return null
  }
  let position = command.startsWith("-", index + 2) ? index + 3 : index + 2
  while (position < command.length && " \t".includes(command[position])) position += 1
  const start = position
  let word = ""
  while (position < command.length && !METACHARACTERS.includes(command[position])) {
    const char = command[position]
    if (char === "\\") {
      if (command.startsWith("\n", position + 1)) {
        position += 2
        continue
      }
      word += command.slice(position + 1, position + 2)
      position += 2
    } else if (char === "'" || char === '"') {
      const close = command.indexOf(char, position + 1)
      if (close < 0) return null
      word += command.slice(position + 1, close)
      position = close + 1
    } else {
      word += char
      position += 1
    }
  }
  if (position === start || /[0-9]/.test(command[start])) return null
  return [position, word]
}

/** A abertura como lida antes da palavra do bash: o fallback quando `heredocAt` lança. */
export function legacyHeredocAt(command: string, index: number): [number, string] | null {
  HEREDOC.lastIndex = index
  const found = HEREDOC.exec(command)
  if (!found || (index > 0 && command[index - 1] === "<")) return null
  let end = index + found[0].length
  while (command.startsWith(CR_MARK, end)) end += 1
  return [end, found[3] + command.slice(index + found[0].length, end)]
}

/**
 * `[fim, palavra]` da aspa ANSI-C `$'...'` em `index`, ou null quando ela nunca fecha: `\` escapa o
 * caractere seguinte, então `$'it\'s'` é a palavra `it's`.
 */
function ansiQuote(command: string, index: number): [number, string] | null {
  let end = index + 2
  let word = ""
  while (end < command.length && command[end] !== "'") {
    if (command[end] === "\\" && end + 1 < command.length) {
      const following = command[end + 1]
      word += "'\\\"".includes(following) ? following : command.slice(end, end + 2)
      end += 2
    } else {
      word += command[end]
      end += 1
    }
  }
  return end < command.length ? [end + 1, word] : null
}

/**
 * O orçamento das leituras extras: `deadline` (ms de `Date.now()`) só existe enquanto elas rodam. A leitura
 * da base não tem orçamento.
 */
export const budget: { deadline: number | null } = { deadline: null }

/** O erro que descarta a leitura extra que o orçamento esgotado interrompe. */
export class Overrun extends Error {}

function budgetSpent(): boolean {
  return budget.deadline !== null && Date.now() > budget.deadline
}

/**
 * Se o orçamento acabou; o que falha, ou responde algo que não seja `true`, não acabou, e as leituras
 * extras rodam como rodavam sem orçamento.
 */
export function spent(): boolean {
  try {
    return parts.budgetSpent() === true
  } catch {
    return false
  }
}

export function check(): void {
  if (budget.deadline !== null && spent()) throw new Overrun()
}

/** As partes novas, chamadas por este objeto para um teste poder trocar uma por outra que lança. */
export const parts = {
  heredocAt,
  plainWordAt,
  budgetSpent,
  tolerantTokens: (command: string, split: boolean, ansi = false, mode: Mode = {}): string[] =>
    tolerantTokens(command, split, ansi, mode),
  prefixTokens: (command: string, split: boolean, ansi = false, mode: Mode = {}): string[] =>
    prefixTokens(command, split, ansi, mode),
}

/** As leituras do delimitador do heredoc, na ordem em que rodam. */
export type Delimiter = "regex" | "bash" | "word"
export const DELIMITERS: Delimiter[] = ["regex", "bash", "word"]

/** As leituras de apoio da passagem: `inline`, `deferred`, `paren` e `delimiter` (ver `stripNoise`). */
export interface Mode {
  inline?: boolean
  deferred?: boolean
  paren?: boolean
  delimiter?: Delimiter
}

/**
 * A abertura em `index` numa leitura do delimitador: `regex`, só a regex da leitura da base, que todo
 * veredito mantém; `bash`, a palavra do bash depois da remoção de aspas (`heredocAt`); `word`, a palavra
 * com as aspas só tiradas (`plainWordAt`). As duas últimas caem na regex quando falham.
 */
export function opener(command: string, index: number, delimiter: Delimiter = "bash"): [number, string] | null {
  if (delimiter === "regex") return legacyHeredocAt(command, index)
  try {
    const found: unknown = delimiter === "word" ? parts.plainWordAt(command, index) : parts.heredocAt(command, index)
    if (found === null) return null
    if (Array.isArray(found) && found.length === 2 && Number.isInteger(found[0]) && typeof found[1] === "string") {
      return [found[0], found[1]]
    }
  } catch {
    // a leitura nova do delimitador que falha descarta só ela
  }
  return legacyHeredocAt(command, index) // como a que devolve algo que não seja o par dela
}

/**
 * `[fechou, índice]` depois do corpo que começa em `index`: a primeira linha que é o delimitador (brancos
 * em volta ignorados), ou com `paren` a que começa pelo delimitador e `)`. Só uma linha com o delimitador
 * fecha, então a busca salta entre as ocorrências dele.
 */
function closing(command: string, index: number, delimiter: string, paren: boolean): [boolean, number] {
  if (!delimiter) {
    while (index < command.length) {
      let end = command.indexOf("\n", index)
      end = end < 0 ? command.length : end
      const line = command.slice(index, end)
      index = end + 1
      const trimmed = line.trim()
      if (trimmed === delimiter) return [true, index]
      if (paren && trimmed.startsWith(")")) return [true, end - line.length + line.indexOf(delimiter)]
    }
    return [false, index]
  }
  let found = command.indexOf(delimiter, index)
  while (found >= 0) {
    const start = found > index ? command.lastIndexOf("\n", found - 1) + 1 : index
    const lineStart = start < index ? index : start
    let end = command.indexOf("\n", found)
    end = end < 0 ? command.length : end
    const line = command.slice(lineStart, end)
    const trimmed = line.trim()
    if (trimmed === delimiter) return [true, end + 1]
    if (paren && trimmed.startsWith(delimiter + ")")) return [true, lineStart + line.indexOf(delimiter) + delimiter.length]
    found = command.indexOf(delimiter, end)
  }
  return [false, command.length]
}

/**
 * O comando sem comentários, corpos de heredoc e continuações de linha, numa de duas leituras do CR.
 * Por padrão `igncr`: todo CR é removido, então `\`+CRLF é continuação. Com `split`, o bash do Linux:
 * todo CR (cru, colado a uma palavra ou escapado por `\`) é um caractere literal da palavra (aqui o
 * `CR_MARK`, nunca branco) e um LF depois dele termina o comando. Um heredoc que nunca fecha engole o
 * resto, como o bash lê; o texto engolido vai para `tails`, uma leitura à parte que o chamador julga.
 * Com `ansi`, um `$'...'` é lido como a aspa ANSI-C do bash (`\'` não a fecha) e reescrito como uma
 * palavra entre aspas simples. Com `inline`, um heredoc que nunca fecha não engole nada: as linhas dele
 * ficam no texto, lidas como comandos. Com `deferred`, os corpos começam na primeira quebra de linha
 * fora de aspas, como o bash lê, nunca numa quebra dentro de uma aspa aberta na linha do `<<`. Com
 * `paren`, a linha que é o delimitador seguido de `)` também fecha o corpo, como o bash 5.2 lê `EOF)`
 * num `$(...)`. `delimiter` é a leitura do delimitador que `opener` usa: a palavra do bash por padrão.
 */
export function stripNoise(command: string, split = false, tails?: string[], ansi = false, mode: Mode = {}): string {
  command = command.replaceAll("\r", split ? CR_MARK : "")
  const out: string[] = []
  let quote: string | null = null
  let pending: string[] = []
  let substitution = false
  let index = 0
  while (index < command.length) {
    const char = command[index]
    if (char === "\n") check()
    if (char === "\\" && quote !== "'") {
      if (index + 1 >= command.length) {
        index += 1 // um `\` solto no fim termina o comando: não pode falhar a leitura e esconder o que vem antes
      } else if (command[index + 1] === "\n") {
        index += 2
      } else {
        out.push(command.slice(index, index + 2))
        index += 2
      }
      continue
    }
    if (ansi && quote === null && command.startsWith("$'", index)) {
      const found = ansiQuote(command, index)
      if (found) {
        out.push("'" + found[1].replaceAll("'", "'\\''") + "'")
        index = found[0]
        continue
      }
    }
    if (quote) {
      if (char === quote) {
        quote = null
        substitution = false
      } else if (quote === '"' && command.startsWith("$(", index)) {
        substitution = true
      }
    } else if (char === "'" || char === '"') {
      quote = char
    } else if (char === "#" && (index === 0 || " \t\n;&|(".includes(command[index - 1]))) {
      const end = command.indexOf("\n", index)
      index = end < 0 ? command.length : end
      continue
    }
    if (char === "<" && (quote === null || (quote === '"' && substitution))) {
      const found = opener(command, index, mode.delimiter)
      if (found) {
        pending.push(found[1])
        out.push(command.slice(index, found[0]))
        index = found[0]
        continue
      }
    }
    out.push(char)
    index += 1
    if (char === "\n" && pending.length && !(mode.deferred && quote && !(quote === '"' && substitution))) {
      for (const delimiter of pending) {
        const start = index
        let closed: boolean
        ;[closed, index] = closing(command, index, delimiter, mode.paren === true)
        if (!closed && mode.inline) {
          index = start
          break
        }
        if (!closed && tails && start < command.length) tails.push(command.slice(start))
      }
      pending = []
    }
  }
  return out.join("")
}

/**
 * Tokeniza como `shlex` posix com pontuação; lança em aspas abertas (o chamador abre). `literal` lê
 * aspas e `\` como caracteres comuns, o que nunca lança.
 * Os tokens vão para `tokens`, que guarda os lidos antes de uma falha.
 */
export function lex(text: string, literal = false, tokens: string[] = []): string[] {
  let index = 0
  while (index < text.length) {
    const char = text[index]
    if (" \t\r".includes(char)) {
      index += 1
      continue
    }
    if (PUNCTUATION.has(char)) {
      let end = index
      while (end < text.length && PUNCTUATION.has(text[end])) end += 1
      tokens.push(text.slice(index, end))
      index = end
      continue
    }
    let word = ""
    while (index < text.length) {
      const c = text[index]
      if (" \t\r".includes(c) || PUNCTUATION.has(c)) break
      if (literal) {
        word += c
        index += 1
      } else if (c === "'") {
        const end = text.indexOf("'", index + 1)
        if (end < 0) throw new Error("no closing quotation")
        word += text.slice(index + 1, end)
        index = end + 1
      } else if (c === '"') {
        index += 1
        for (;;) {
          if (index >= text.length) throw new Error("no closing quotation")
          const d = text[index]
          if (d === '"') {
            index += 1
            break
          }
          if (d === "\\") {
            if (index + 1 >= text.length) throw new Error("no closing quotation")
            const next = text[index + 1]
            word += next === '"' || next === "\\" ? next : "\\" + next
            index += 2
          } else {
            word += d
            index += 1
          }
        }
      } else if (c === "\\") {
        if (index + 1 >= text.length) throw new Error("no escaped character")
        word += text[index + 1]
        index += 2
      } else {
        word += c
        index += 1
      }
    }
    tokens.push(word)
  }
  return tokens
}

/**
 * O índice do `)` que fecha o `$(` cujo texto começa em `index`, lendo aspas e parênteses aninhados;
 * `command.length` quando nenhum fecha, como o bash lê o resto para dentro dele.
 */
function substitutionEnd(command: string, index: number): number {
  let depth = 1
  let quote: string | null = null
  while (index < command.length) {
    const char = command[index]
    if (char === "\\" && quote !== "'") {
      index += 2
      continue
    }
    if (quote) {
      if (char === quote) quote = null
    } else if (char === "'" || char === '"') {
      quote = char
    } else if (char === "(") {
      depth += 1
    } else if (char === ")") {
      depth -= 1
      if (depth === 0) return index
    }
    index += 1
  }
  return command.length
}

/**
 * O texto de cada `$(...)` entre aspas duplas: o lexer o lê como parte de uma palavra, e o bash o roda
 * como comando. `$((` é aritmética e não roda nada; um comentário é pulado.
 */
export function quotedSubstitutions(command: string): string[] {
  const found: string[] = []
  let quote: string | null = null
  let index = 0
  while (index < command.length) {
    const char = command[index]
    if (char === "\\" && quote !== "'") {
      index += 2
      continue
    }
    if (quote === "'") {
      if (char === "'") quote = null
    } else if (quote === '"') {
      if (char === '"') {
        quote = null
      } else if (command.startsWith("$(", index) && !command.startsWith("$((", index)) {
        const end = substitutionEnd(command, index + 2)
        found.push(command.slice(index + 2, end))
        index = end + 1
        continue
      }
    } else if (char === "'" || char === '"') {
      quote = char
    } else if (char === "#" && (index === 0 || " \t\n;&|(".includes(command[index - 1]))) {
      const end = command.indexOf("\n", index)
      if (end < 0) break
      index = end
      continue
    }
    index += 1
  }
  return found
}

export function tokensOf(command: string, split = false, tails?: string[], ansi = false, mode: Mode = {}): string[] {
  return lex(stripNoise(command, split, tails, ansi, mode))
}

/**
 * Os tokens de um comando que não tokeniza inteiro, uma linha lógica por vez (continuações juntadas,
 * corpos de heredoc que fecham removidos): a linha que ainda falha lê aspas e `\` como caracteres comuns.
 */
function tolerantTokens(command: string, split = false, ansi = false, mode: Mode = {}): string[] {
  const tokens: string[] = []
  for (const line of stripNoise(command, split, undefined, ansi, mode).split("\n")) {
    check()
    let found: string[]
    try {
      found = lex(line)
    } catch {
      found = lex(line, true)
    }
    tokens.push(...found, "\n")
  }
  return tokens
}

/**
 * Os tokens que uma leitura que não tokeniza dá antes da palavra em que falha: o que precede uma aspa
 * aberta, sem quebrar linhas e sem aspas literais, à parte de `tolerantTokens`.
 */
function prefixTokens(command: string, split = false, ansi = false, mode: Mode = {}): string[] {
  const tokens: string[] = []
  const text = stripNoise(command, split, undefined, ansi, mode)
  try {
    lex(text, false, tokens)
  } catch {
    // os tokens antes da palavra que falha ficam
  }
  return tokens
}

const within = (word: string, set: string): boolean => [...word].every((c) => set.includes(c))
const touches = (word: string, set: string): boolean => [...word].some((c) => set.includes(c))

export const isSeparator = (token: string): boolean => token.length > 0 && within(token, SEPARATORS)

export function segments(tokens: string[]): string[][] {
  const found: string[][] = [[]]
  for (const token of tokens) {
    if (isSeparator(token)) found.push([])
    else found[found.length - 1].push(token)
  }
  return found.filter((words) => words.length > 0)
}

export const program = (word: string): string => basename(word).toLowerCase().replace(/\.exe$/, "")

/**
 * O segmento a partir do programa: atribuições, palavras-chave e invólucros pulados. `byPath` lê também o
 * invólucro pelo nome do programa (`/usr/bin/env`, `env.exe`); quem liberaria mais por causa disso (um `cd`,
 * um `timeout`) lê só a forma nua.
 */
export function commandWords(input: string[], byPath = true): string[] {
  let words = input
  while (words.length) {
    let head = words[0]
    if (byPath && !ASSIGNMENT.test(head) && WRAPPERS.includes(program(head))) head = program(head)
    if (ASSIGNMENT.test(head) || PREFIXES.includes(head)) {
      words = words.slice(1)
    } else if (head === "timeout") {
      words = words.slice(1)
      while (words.length && words[0].startsWith("-")) {
        words = ["-s", "-k", "--signal", "--kill-after"].includes(words[0]) ? words.slice(2) : words.slice(1)
      }
      words = words.slice(1)
    } else {
      break
    }
  }
  return words
}

/** As palavras do segmento, cada redirecionamento solto com o descritor e o alvo. */
export function withoutRedirects(words: string[]): string[] {
  const kept: string[] = []
  let skip = false
  for (const word of words) {
    if (word && within(word, "<>&|") && touches(word, "<>")) {
      if (kept.length && /^\d+$/.test(kept[kept.length - 1])) kept.pop()
      skip = true
    } else if (skip) {
      skip = false
    } else {
      kept.push(word)
    }
  }
  return kept
}

export interface GitCall {
  subcommand: string
  args: string[]
  directory: string | null
}

/** O diretório depois de `cd target`, ou null quando o texto não o revela. */
export function moved(directory: string | null, target: string): string | null {
  if (target.includes("$") || target.includes("`") || target === "-") return null
  const expanded = target === "~" || target.startsWith("~/") ? join(homedir(), target.slice(1)) : target
  if (isAbsolute(expanded)) return expanded
  return directory === null ? null : join(directory, expanded)
}

export function gitCall(words: string[], directory: string | null): GitCall | null {
  if (!words.length || basename(words[0]) !== "git") return null
  let rest = words.slice(1)
  let where = directory
  while (rest.length && rest[0].startsWith("-")) {
    if (GLOBAL_VALUE_OPTIONS.includes(rest[0])) {
      if (rest[0] === "-C" && rest.length > 1) where = moved(where, rest[1])
      rest = rest.slice(2)
    } else {
      rest = rest.slice(1)
    }
  }
  return rest.length ? { subcommand: rest[0], args: rest.slice(1), directory: where } : null
}

/** As palavras depois de `gh`, sem `-R`/`--repo` e com as duas do comando na frente (`subcommandFirst`), ou null. */
export function ghCall(words: string[]): string[] | null {
  if (!words.length || basename(words[0]) !== "gh") return null
  let rest = words.slice(1)
  const kept: string[] = []
  while (rest.length) {
    if (rest[0] === "-R" || rest[0] === "--repo") rest = rest.slice(2)
    else if (rest[0].startsWith("--repo=") || rest[0].startsWith("-R")) rest = rest.slice(1)
    else {
      kept.push(rest[0])
      rest = rest.slice(1)
    }
  }
  return subcommandFirst(kept)
}

/** `pr -B main create` como `pr create -B main`: o gh aceita a opção antes do subcomando e, como o grupo não a conhece, lê a
 * palavra seguinte como o valor dela, salvo com `=` ou numa opção curta mais longa (`-Bmain`). */
function subcommandFirst(args: string[]): string[] {
  const names: string[] = []
  const options: string[] = []
  let index = 0
  while (index < args.length && names.length < 2) {
    const arg = args[index]
    let size = 1
    if (!arg.startsWith("-")) names.push(arg)
    else {
      if (!arg.includes("=") && (arg.startsWith("--") || arg.length === 2)) size = 2
      options.push(...args.slice(index, index + size))
    }
    index += size
  }
  return [...names, ...options, ...args.slice(index)]
}

/** As palavras depois de `az repos pr` de uma chamada `az repos pr <subcomando>`, ou null. A chamada é `az repos pr`
 * quando QUALQUER posição depois de `az` tem `repos` seguido de `pr`: uma opção global (`--only-show-errors`,
 * `-o json`, `--query repos`) pode estar no meio e o valor dela pode ser a palavra `repos`, o que lê a chamada
 * pelo pior caso. */
export function azCall(words: string[]): string[] | null {
  if (words.length < 4 || basename(words[0]) !== "az") return null
  for (let index = 1; index < words.length - 2; index++) {
    if (words[index] === "repos" && words[index + 1] === "pr") return words.slice(index + 1)
  }
  return null
}

/** O valor de `--long x`, `--long=x`, `-s x` ou `-sx`; vale o último. */
export function optionValue(args: string[], long: string, short: string): string | null {
  let value: string | null = null
  args.forEach((arg, index) => {
    if (arg === long || arg === short) value = index + 1 < args.length ? args[index + 1] : null
    else if (arg.startsWith(long + "=")) value = arg.slice(long.length + 1)
    else if (arg.startsWith(short) && !arg.startsWith("--") && arg.length > short.length) {
      value = arg.slice(short.length).replace(/^=+/, "")
    }
  })
  return value
}
