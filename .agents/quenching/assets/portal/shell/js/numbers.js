// Números como a pessoa os escreve em pt-BR, sem adivinhar: o ponto separa milhares (de três em três) e a vírgula é o
// decimal. `1.500` é mil e quinhentos; `1.5` não é número. O servidor lê pela mesma regra (`panels/okrs.py`).
const PT = /^-?(?:[1-9]\d{0,2}(?:\.\d{3})+|\d+)(?:,\d+)?$/;

export function parseNumber(text) {
  const typed = String(text).trim();
  return PT.test(typed) ? Number(typed.replace(/\./g, "").replace(",", ".")) : null;
}

// Como o número vai para um campo ou para a tela: vírgula decimal e sem separador de milhar, que assim se lê de um só
// jeito e volta igual.
export function formatNumber(value) {
  if (value === null || value === undefined) return "";
  return typeof value === "number" ? value.toLocaleString("pt-BR", { useGrouping: false, maximumFractionDigits: 20 }) : String(value);
}

// O que dizer ao lado do campo antes de gravar; null com o campo vazio.
export function understood(text) {
  if (!String(text).trim()) return null;
  const value = parseNumber(text);
  return value === null ? { invalid: true, text: "não é um número: use vírgula para decimais, como em 1.500,25" }
    : { invalid: false, text: `entendido como ${formatNumber(value)}` };
}

// Por que um resultado de medida com valor não tem barra.
export function whyNoBar({ baseline, target, combine }) {
  const missing = (value) => value === null || value === undefined;
  if (missing(target)) return "falta a meta";
  if (missing(baseline)) return combine === "sum" ? "a meta é zero e não há linha de base" : "falta a linha de base";
  return "a meta é igual à linha de base";
}
