import { readdirSync, readFileSync, statSync } from "node:fs"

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
