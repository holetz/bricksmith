import { lstatSync, readdirSync, readFileSync, readlinkSync, statSync } from "node:fs"
import { dirname, isAbsolute, join, parse, resolve, sep } from "node:path"

/** O teto de links de um caminho: o kernel para em 40; o Python segue até o fim. */
export const MAX_LINKS = 1000
const PARTS = sep === "\\" ? /[\\/]/ : "/"

/**
 * O caminho real, pelo mesmo percurso do `os.path.realpath` do motor Python, componente a componente:
 * o alvo de um link volta à pilha, `..` vale sobre a pasta já resolvida (nunca sobre o texto), e o que
 * não existe fica como está. Um ciclo deixa o link sem resolver. Null além de `MAX_LINKS`: quem chama
 * nega. `realpathSync` não serve: a do Node colapsa `..` antes de seguir o link.
 */
export function realPath(path: string): string | null {
  const absolute = isAbsolute(path) ? path : process.cwd() + sep + path
  let resolved = parse(absolute).root
  // Um `{ link }` na pilha marca que o alvo dele acabou de ser resolvido.
  const rest: Array<string | { link: string }> = absolute.slice(resolved.length).split(PARTS).reverse()
  const seen = new Map<string, string | null>()
  let followed = 0
  while (rest.length) {
    const part = rest.pop()!
    if (typeof part !== "string") seen.set(part.link, resolved)
    else if (part === "..") resolved = dirname(resolved)
    else if (part && part !== ".") {
      const next = join(resolved, part)
      let target: string
      try {
        if (!lstatSync(next).isSymbolicLink()) {
          resolved = next
          continue
        }
        if (seen.has(next)) {
          resolved = seen.get(next) ?? next
          continue
        }
        if (++followed > MAX_LINKS) return null
        target = readlinkSync(next)
      } catch {
        resolved = next
        continue
      }
      seen.set(next, null)
      const root = parse(target).root
      if (root) resolved = resolve(resolved, root)
      rest.push({ link: next }, ...target.slice(root.length).split(PARTS).reverse())
    }
  }
  return resolved
}

/**
 * Tudo o que o motor lê do disco passa por aqui, para o teste contar as leituras: um comando sem
 * casamento não pode tocar o sistema de arquivos.
 */
export interface Probe {
  /** O texto do arquivo, ou null quando não há como ler. */
  read(path: string): string | null
  /** O mtime em ms, ou null quando o arquivo não existe. */
  stamp(path: string): number | null
  /** Se o caminho existe (arquivo ou diretório). */
  exists(path: string): boolean
  isFile(path: string): boolean
  /** Os nomes de um diretório, ou null quando não há como listar. Ausente: nenhuma listagem. */
  list?(path: string): string[] | null
}

export const disk: Probe = {
  read(path) {
    try {
      return readFileSync(path, "utf-8")
    } catch {
      return null
    }
  },
  stamp(path) {
    try {
      return statSync(path).mtimeMs
    } catch {
      return null
    }
  },
  exists(path) {
    try {
      statSync(path)
      return true
    } catch {
      return false
    }
  },
  isFile(path) {
    try {
      return statSync(path).isFile()
    } catch {
      return false
    }
  },
  list(path) {
    try {
      return readdirSync(path)
    } catch {
      return null
    }
  },
}
