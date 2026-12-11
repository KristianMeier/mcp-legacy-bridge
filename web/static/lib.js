// Små hjælpere. Al tekst sættes som ren tekst, så data fra databasen eller
// Claude aldrig kan blive til HTML på siden.

export const $ = (selector) => document.querySelector(selector);

/** Lav et element: el("p", { class: "note" }, "tekst", andetElement) */
export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat().filter((c) => c !== null && c !== undefined));
  return node;
}

async function readJson(reply) {
  const data = await reply.json().catch(() => ({}));
  if (!reply.ok) throw new Error(data.error ?? `Serveren svarede med fejl ${reply.status}.`);
  return data;
}

export const getJson = async (url) => readJson(await fetch(url));

export const postJson = async (url, data) => readJson(await fetch(url, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(data),
}));

/** Ét værktøjskald gennem MCP-serveren. Siger til, så loggen kan opdateres. */
export async function callTool(role, tool, args) {
  try {
    return await postJson("api/tool", { role, tool, arguments: args });
  } finally {
    document.dispatchEvent(new Event("tool-called"));
  }
}

const number = new Intl.NumberFormat("da-DK", { maximumFractionDigits: 0 });
const money = new Intl.NumberFormat("da-DK", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const day = new Intl.DateTimeFormat("da-DK", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" });

export const fmtNumber = (n) => number.format(n);
export const fmtMoney = (n) => `${money.format(n)} kr.`;
export const fmtDate = (iso) => day.format(new Date(`${iso}T00:00:00Z`));
export const pretty = (value) => JSON.stringify(value, null, 2);

/** En overskrift, man kan folde ud, med kode indeni. */
export const details = (title, code) => el("details", {}, el("summary", {}, title), el("pre", { tabindex: "0" }, code));

export function fail(target, error) {
  // fetch kaster TypeError, når der slet ikke er forbindelse.
  const message = error instanceof TypeError
    ? "Siden kan ikke få fat i serveren. Tjek, at Docker kører: docker compose ps"
    : error.message;
  target.replaceChildren(el("p", { class: "error", role: "alert" }, message));
}

/** Slå en knap fra, mens noget kører. */
export async function whileBusy(button, work) {
  button.disabled = true;
  try {
    return await work();
  } finally {
    button.disabled = false;
  }
}
