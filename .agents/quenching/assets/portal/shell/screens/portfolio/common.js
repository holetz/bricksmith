// O que a tela Marcos, o Portfólio e o Gantt dividem: a escrita no painel e o formulário curto em diálogo (do kit). Cada
// escrita é um verbo do store; a tela recarrega depois.
import { api, FormDialog } from "/static/js/kit.js";

export { FormDialog };
export const BASE = "/api/panels/portfolio";
export const write = (name, body) => api(`${BASE}/${name}`, { method: "POST", body });
export const specHref = (id) => "#/tarefas/" + encodeURIComponent("spec:" + id);
export const milestoneHref = (id) => "#/portfolio/marcos/" + encodeURIComponent(id);
