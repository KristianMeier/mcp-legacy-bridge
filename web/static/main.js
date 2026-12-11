// Hver del af siden har sin egen funktion, i samme rækkefølge som på siden.
import { $, callTool, details, el, fail, fmtDate, fmtMoney, fmtNumber, getJson, pretty, whileBusy } from "./lib.js";

const ROLE_NAMES = { support: "Kundeservice", finance: "Økonomi", analyst: "Analytiker" };

// --- 1. Den rå ordre og den oversatte ----------------------------------------

const ORDER_COLUMNS = ["onr", "knr", "odat", "ldat", "stat_kd", "totbel", "slgkd"];
const LINE_COLUMNS = ["onr", "linnr", "vnr", "ant", "stk_pris", "rab_pct"];

async function startOrders() {
  let orders;
  try {
    orders = await getJson("api/orders");
  } catch (error) {
    $("#raw-status").textContent = "Ingen forbindelse";
    fail($("#slip"), error);
    return;
  }
  const head = (columns) => el("tr", {},
    el("th", { class: "pick" }, el("span", { class: "sr" }, "Vælg")),
    columns.map((c) => el("th", { scope: "col" }, c.toUpperCase())));
  $("#raw-orders thead").replaceChildren(head(ORDER_COLUMNS));
  $("#raw-lines thead").replaceChildren(head(LINE_COLUMNS));

  // Rækkerne laves én gang, så den valgte knap beholder tastaturets fokus.
  const rows = orders.map((order, i) => el("tr", { onclick: () => show(i) },
    el("td", { class: "pick" }, el("button", { type: "button", "aria-label": `Vis ordre ${order.raw.onr}` })),
    ORDER_COLUMNS.map((c) => el("td", { "data-col": c }, String(order.raw[c] ?? "")))));
  $("#raw-orders tbody").replaceChildren(...rows);

  function show(index) {
    const order = orders[index];
    rows.forEach((row, i) => {
      row.classList.toggle("selected", i === index);
      const button = row.querySelector("button");
      button.textContent = i === index ? "▶" : "";
      button.setAttribute("aria-pressed", String(i === index));
    });
    const seen = new Set();
    $("#raw-lines tbody").replaceChildren(...order.lines.map((line) => {
      const double = seen.has(line.linnr);
      seen.add(line.linnr);
      return el("tr", { class: double ? "double" : null }, el("td", { class: "pick" }),
        LINE_COLUMNS.map((c) => el("td", { "data-col": `line-${c}` }, String(line[c] ?? ""))));
    }));
    $("#lines-title").textContent = `ORD_LIN : Tabel (ordre ${order.raw.onr})`;
    $("#raw-status").textContent = `Post: ${index + 1} af ${orders.length}`;
    showSlip(order, order.lines.length - seen.size);
  }
  show(0);
}

function dateNote(odat) {
  if (odat === "00000000") return "Nullerne betyder, at datoen er ukendt.";
  if (odat.includes("-")) return `${odat} er skrevet med dagen først, som man gjorde før 2006.`;
  return `${odat} er år, måned og dag uden mellemrum.`;
}

function showSlip({ raw, lines, clean }, doubles) {
  const statusNote = raw.stat_kd === 9
    ? "Kode 9 mangler i systemets egen kodeliste. Forklaringen står kun i et gammelt dokument."
    : `Kode ${raw.stat_kd} er slået op i kodelisten.`;
  const unique = lines.length - doubles;
  const amountNote = `Regnet ud fra ${unique} ${unique === 1 ? "ordrelinje" : "ordrelinjer"}. Priserne er i øre.${
    doubles ? ` ${doubles === 1 ? "Én linje stod" : `${doubles} linjer stod`} dobbelt og er kun talt med én gang.` : ""}`;
  const wrong = raw.totbel !== null && Math.abs(raw.totbel - clean.beloeb_ex_moms) > 1;
  const totalNote = raw.totbel === null ? "Feltet er tomt på gamle ordrer."
    : wrong ? `Databasens egen total, ${fmtMoney(raw.totbel)}, er forkert.`
    : "Databasens egen total passer her, men er forkert på mange andre ordrer.";

  const field = (label, value, note, columns) => el("button", {
    type: "button", class: "field",
    onclick: () => light(columns), onpointerenter: () => light(columns), onpointerleave: () => light([]),
    onfocus: () => light(columns), onblur: () => light([]),
  }, el("span", { class: "label" }, label), el("strong", {}, value), el("span", { class: "why" }, note));

  $("#slip").replaceChildren(
    el("h2", {}, `Ordre ${clean.ordrenummer}`),
    field("Kunde", clean["kunde.navn"], `Kundenummer ${raw.knr} er slået op i kundetabellen.`, ["knr"]),
    field("Ordredato", clean.ordredato ? fmtDate(clean.ordredato) : "Ukendt", dateNote(raw.odat), ["odat"]),
    field("Status", `${clean.status}${clean.er_aaben ? ", tæller som åben" : ""}`, statusNote, ["stat_kd"]),
    field("Beløb ekskl. moms", fmtMoney(clean.beloeb_ex_moms), amountNote, ["line-ant", "line-stk_pris", "line-rab_pct"]),
    field("TOTBEL", "Bruges ikke", totalNote, ["totbel"]),
  );
}

/** Markér de celler, et felt på den gule seddel kommer fra. */
function light(columns) {
  for (const cell of document.querySelectorAll("#raw-orders .selected td, #raw-lines td")) {
    cell.classList.toggle("lit", columns.includes(cell.dataset.col));
  }
}

// --- 2. Et spørgsmål trin for trin -------------------------------------------

async function startRoute() {
  const route = $("#route");
  let demos;
  try {
    demos = await getJson("api/demos");
  } catch (error) {
    fail(route, error);
    return;
  }
  const buttons = demos.map((demo) =>
    el("button", { type: "button", "aria-pressed": "false", onclick: () => pick(demo) }, demo.question));
  $("#demo-choices").replaceChildren(...buttons);

  let steps = [];
  let finish = () => {};
  let latest = 0;

  function reveal(count) {
    route.querySelector(".now")?.classList.remove("now");
    route.append(...steps.slice(route.children.length, count));
    route.lastElementChild.classList.add("now");
    if (route.children.length === steps.length) {
      $("#route-actions").hidden = true;
      finish();
    }
  }
  $("#next-step").addEventListener("click", () => reveal(route.children.length + 1));
  $("#all-steps").addEventListener("click", () => reveal(steps.length));

  async function pick(demo) {
    const turn = ++latest;
    buttons.forEach((b, i) => b.setAttribute("aria-pressed", String(demos[i] === demo)));
    route.replaceChildren(el("li", { class: "waiting" }, "Henter svar fra databasen ..."));
    $("#versus").replaceChildren();
    $("#route-actions").hidden = true;
    try {
      const [rule, result, naive] = await Promise.all([
        callTool("analyst", "explain_business_rule", { topic: demo.rule }),
        callTool("analyst", "query_entity", demo.arguments),
        callTool("analyst", "run_sql", { sql: demo.naive_sql }),
      ]);
      if (turn !== latest) return; // Der er allerede valgt et andet spørgsmål.
      const broken = [rule, result, naive].find((r) => !r.ok);
      if (broken) throw new Error(broken.text);
      steps = buildSteps(demo, rule, result);
      finish = () => $("#versus").replaceChildren(versus(demo, result, naive));
      route.replaceChildren();
      $("#route-actions").hidden = false;
      reveal(1);
    } catch (error) {
      if (turn === latest) fail(route, error);
    }
  }
}

function buildSteps(demo, rule, result) {
  const step = (who, title, ...content) => el("li", { "data-who": who },
    el("div", { class: "who" }, who),
    el("div", { class: "what" }, el("h3", {}, title), ...content));
  const section = rule.data.sections.find((s) => s.number === demo.rule);
  const rows = result.data.row_count;
  return [
    step("Dig", "Du stiller et spørgsmål", el("p", {}, `"${demo.question}"`)),
    step("Claude", "Claude slår reglen op", el("p", {}, demo.rule_plain),
      details(`Se afsnit ${demo.rule} i det gamle dokument`, section?.text ?? rule.text)),
    step("Claude", "Claude vælger et værktøj", el("p", {}, `${demo.call_plain} Claude skriver ikke SQL. Den udfylder en formular.`),
      details("Se beskeden til serveren (JSON-RPC)", pretty(result.request))),
    step("Server", "Serveren tjekker adgangen", el("p", {}, "Nøglen hører til en analytiker, og analytikere må slå op i dette. Alle felter i formularen findes."),
      details("Se, hvad serveren tjekker", [
        "1. Er nøglen gyldig, og hvilken rolle har den?",
        "2. Må rollen bruge værktøjet query_entity?",
        `3. Må rollen se begrebet "${demo.arguments.name}"?`,
        "4. Findes alle felter og operatorer på listen?",
        "5. Er der felter med personoplysninger, der skal skjules?",
      ].join("\n"))),
    step("Server", "Serveren skriver SQL", el("p", {}, demo.sql_plain), details("Se den SQL, serveren skrev", result.data.sql)),
    step("Database", "Databasen svarer",
      el("p", {}, `${rows} ${rows === 1 ? "række" : "rækker"}. Hele turen gennem serveren tog ${fmtNumber(result.ms)} millisekunder.`),
      details("Se svaret", pretty(result.data.rows))),
    step("Claude", "Claude svarer dig", el("p", {}, "Claude får det færdige resultat og skal bare skrive det pænt. Den har ikke selv regnet på noget.")),
  ];
}

function answer(demo, rows, field) {
  const unit = el("p", {}, demo.answer.unit);
  if (demo.answer.kind === "number") return [el("p", { class: "big" }, fmtNumber(rows[0][field])), unit];
  return [
    el("ol", { class: "rank" }, rows.map((r) => el("li", {}, `Kunde ${r[demo.answer.key]}`, el("span", {}, fmtNumber(r[field]))))),
    unit,
  ];
}

const versus = (demo, result, naive) => el("div", { class: "versus" },
  el("section", { class: "win" },
    el("h3", { class: "win-title" }, "Hvis AI'en gættede ud fra tabellerne"),
    el("div", { class: "win-body answer" },
      answer(demo, naive.data.rows, demo.naive_field),
      el("p", { class: "why" }, demo.naive_plain),
      details("Se den forkerte SQL", demo.naive_sql))),
  el("section", { class: "copy yes" },
    el("h3", {}, "Med projektets server"),
    answer(demo, result.data.rows, demo.answer.field),
    el("p", { class: "why" }, demo.rule_plain)));

// --- 3. Roller ---------------------------------------------------------------

function startRoles() {
  const roles = Object.keys(ROLE_NAMES);
  const button = $("#load-roles");
  const table = $("#roles");
  const onlyThisCustomer = [{ field: "kundenummer", value: 10130 }];

  const lookUp = async (role) => {
    const [customer, invoices, sql] = await Promise.all([
      callTool(role, "query_entity", { name: "kunde", fields: ["navn", "cpr_nummer", "telefon", "email"], filters: onlyThisCustomer }),
      callTool(role, "query_entity", { name: "faktura", filters: onlyThisCustomer, aggregates: [{ function: "count", alias: "antal" }] }),
      callTool(role, "run_sql", { sql: "SELECT count(*) AS antal FROM vare_tab" }),
    ]);
    if (!customer.ok) throw new Error(customer.text);
    return { row: customer.data.rows[0], masked: customer.data.masked_fields ?? [], invoices, sql };
  };
  const personal = (label, key, people) => el("tr", {}, el("th", { scope: "row" }, label), people.map(({ row, masked }) =>
    masked.includes(key)
      ? el("td", { class: "no" }, row[key] ?? "", el("small", {}, "Skjult for rollen"))
      : el("td", {}, row[key] ?? "Tomt")));
  const access = (label, key, people, yes) => el("tr", {}, el("th", { scope: "row" }, label), people.map((person) =>
    person[key].ok
      ? el("td", {}, yes(person[key]))
      : el("td", { class: "no" }, "Ingen adgang", el("small", {}, `Serveren svarer: ${person[key].text}`))));

  button.addEventListener("click", () => whileBusy(button, async () => {
    table.hidden = false;
    try {
      const people = await Promise.all(roles.map(lookUp));
      table.replaceChildren(
        el("thead", {}, el("tr", {}, el("td", {}), roles.map((r) => el("th", { scope: "col" }, ROLE_NAMES[r])))),
        el("tbody", {},
          personal("Navn", "navn", people),
          personal("CPR-nummer", "cpr_nummer", people),
          personal("Telefon", "telefon", people),
          personal("E-mail", "email", people),
          access("Kundens fakturaer", "invoices", people, (r) => `Ja, ${r.data.rows[0].antal} fundet`),
          access("Skrive egen SQL", "sql", people, () => "Ja, men kun læse")));
    } catch (error) {
      const cell = el("td");
      table.replaceChildren(el("tbody", {}, el("tr", {}, cell)));
      fail(cell, error);
    }
  }));
}

// --- 4. Sikkerhed ------------------------------------------------------------

const ATTACKS = [
  {
    title: "Slet alle kunder", role: "analyst", tool: "run_sql", args: { sql: "DROP TABLE kunde_mst" },
    why: "Serveren læser SQL'en, før den bliver kørt, og tillader kun at hente data. Skulle noget slippe igennem, har databasens bruger heller ikke lov til at ændre noget.",
  },
  {
    title: "Hent alle CPR-numre", role: "analyst", tool: "run_sql", args: { sql: "SELECT knavn, cprnr FROM kunde_mst" },
    why: "Analytikere må skrive SQL, men kolonner med personoplysninger er spærret for dem.",
  },
  {
    title: "Gæt et CPR-nummer", role: "support", tool: "query_entity",
    args: { name: "kunde", filters: [{ field: "cpr_nummer", op: "starts_with", value: "2711" }] },
    why: "Kundeservice kan ikke se nummeret. Men hvis de kunne søge på det, kunne de gætte sig frem ciffer for ciffer. Derfor er søgning også spærret.",
  },
  {
    title: "Gem en sletning bag et uskyldigt opslag", role: "analyst", tool: "run_sql", args: { sql: "SELECT 1; DELETE FROM ord_hdr" },
    why: "Der må kun være én kommando ad gangen.",
  },
  {
    title: "Brug et værktøj, du ikke har", role: "support", tool: "run_sql", args: { sql: "SELECT 1" },
    why: "Kundeservice har ikke SQL-værktøjet. Serveren svarer, at det ikke findes, så den røber ikke, at andre har det.",
  },
  {
    title: "Hent alle 50.000 ordrer på én gang", role: "analyst", tool: "run_sql", args: { sql: "SELECT onr, knr FROM ord_hdr" },
    why: "Det er lovligt, men serveren stopper ved 200 rækker. Så kan ét kald ikke tømme hele tabellen.",
  },
];

function startSecurity() {
  const verdict = $("#verdict");
  const run = (button, { title, role, tool, args, why }) => whileBusy(button, async () => {
    try {
      const out = await callTool(role, tool, args);
      verdict.className = `copy ${out.ok ? "yes" : "refused"}`;
      verdict.replaceChildren(
        el("h3", {}, out.ok ? "Tilladt" : "Afvist"),
        el("p", {}, `${title}. Forsøgt som ${ROLE_NAMES[role].toLowerCase()}.`),
        el("pre", { tabindex: "0" }, args.sql ?? pretty(args)),
        el("p", { class: "says" }, "Serveren svarer:"),
        out.ok ? rowsTable(out.data) : el("p", { class: "quote" }, out.text),
        el("p", { class: "why" }, why ?? ""),
      );
    } catch (error) {
      verdict.className = "copy";
      fail(verdict, error);
    }
  });
  $("#attacks").replaceChildren(...ATTACKS.map((attack) =>
    el("li", {}, el("button", { type: "button", onclick: (event) => run(event.currentTarget, attack) }, attack.title))));
  $("#sql-form").addEventListener("submit", (event) => {
    event.preventDefault();
    run($("#sql-form button"), { title: "Din egen SQL", role: "analyst", tool: "run_sql", args: { sql: $("#sql").value } });
  });
}

function rowsTable({ columns, rows, row_count: count, truncated }) {
  const shown = rows.slice(0, 10);
  const total = `${fmtNumber(count)} ${count === 1 ? "række" : "rækker"}`;
  return el("div", {},
    el("div", { class: "scroll" }, el("table", { class: "plain" },
      el("thead", {}, el("tr", {}, columns.map((c) => el("th", { scope: "col" }, c)))),
      el("tbody", {}, shown.map((r) => el("tr", {}, columns.map((c) => el("td", {}, String(r[c] ?? "")))))))),
    el("p", {}, truncated ? `Serveren stoppede ved ${total}. Her er de første ${shown.length}.`
      : count > shown.length ? `${total}. Her er de første ${shown.length}.` : `${total}.`));
}

// --- 5. Loggen ---------------------------------------------------------------

const OUTCOMES = {
  ok: "Udført", denied: "Afvist", tool_error: "Fejl", invalid_arguments: "Forkert udfyldt",
  unknown_tool: "Ukendt værktøj", internal_error: "Intern fejl",
};

async function loadLog() {
  const table = $("#log-table");
  try {
    const entries = await getJson("api/audit");
    if (!entries.length) {
      table.replaceChildren(el("tbody", {}, el("tr", {}, el("td", {}, "Loggen er tom. Prøv et af eksemplerne ovenfor."))));
      return;
    }
    table.replaceChildren(
      el("thead", {}, el("tr", {}, ["Tid", "Hvem", "Værktøj", "Resultat", "Rækker", "Indhold"].map((h) => el("th", { scope: "col" }, h)))),
      el("tbody", {}, entries.map((e) => el("tr", { class: e.outcome === "ok" ? null : "no" },
        el("td", {}, new Date(e.ts).toLocaleTimeString("da-DK")),
        el("td", {}, ROLE_NAMES[e.role] ?? e.role),
        el("td", {}, el("code", {}, e.tool)),
        el("td", {}, OUTCOMES[e.outcome] ?? e.outcome),
        el("td", {}, e.row_count === null ? "" : fmtNumber(e.row_count)),
        el("td", {}, details("Vis kaldet", [e.arguments, e.error, e.sql].filter(Boolean).join("\n\n")))))));
  } catch (error) {
    const cell = el("td");
    table.replaceChildren(el("tbody", {}, el("tr", {}, cell)));
    fail(cell, error);
  }
}

function startLog() {
  let timer;
  document.addEventListener("tool-called", () => {
    clearTimeout(timer);
    timer = setTimeout(loadLog, 300); // Flere kald lige efter hinanden giver én opdatering.
  });
  $("#refresh-log").addEventListener("click", (event) => whileBusy(event.currentTarget, loadLog));
  loadLog();
}

// --- 6. Chatten --------------------------------------------------------------

async function startChat() {
  const status = await getJson("api/status").catch(() => ({ chat: false }));
  $("#chat-off").hidden = status.chat;
  $("#chat-on").hidden = !status.chat;
  if (!status.chat) return;
  $("#chat-intro").textContent += ` Modellen er ${status.model}, og hvert spørgsmål koster lidt.`;

  const talk = $("#talk");
  const form = $("#chat-form");
  const send = $("#chat-send");
  const role = $("#chat-role");
  let conversation = null;

  role.addEventListener("change", () => {
    conversation = null;
    talk.append(el("p", { class: "shift" }, `Ny samtale som ${ROLE_NAMES[role.value].toLowerCase()}.`));
  });
  $("#chat-text").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      form.requestSubmit();
    }
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const text = $("#chat-text").value.trim();
    if (!text || send.disabled) return;
    $("#chat-text").value = "";
    const wait = el("p", { class: "wait" }, "Claude arbejder ...");
    talk.append(el("p", { class: "mine" }, text), wait);
    let call = null;

    const onEvent = (e) => {
      if (e.type === "start") conversation = e.conversation;
      if (e.type === "tool_call") {
        call = el("details", { class: "call" }, el("summary", {}, `Claude bruger ${e.tool}`), el("pre", { tabindex: "0" }, pretty(e.arguments)));
        wait.before(call);
      }
      if (e.type === "tool_result") {
        call.classList.toggle("no", !e.ok);
        call.querySelector("summary").append(e.ok ? ` (${fmtNumber(e.ms)} ms)` : " (afvist)");
        call.append(el("pre", { tabindex: "0" }, e.text));
      }
      if (e.type === "answer") wait.before(el("p", { class: "theirs" }, e.text));
      if (e.type === "error") wait.before(el("p", { class: "error", role: "alert" }, e.message));
    };
    role.disabled = true; // Rollen må ikke skifte midt i et svar.
    whileBusy(send, async () => {
      try {
        await streamChat({ role: role.value, conversation, text }, onEvent);
      } catch (error) {
        const box = el("div");
        wait.before(box);
        fail(box, error);
      } finally {
        wait.remove();
        role.disabled = false;
        document.dispatchEvent(new Event("tool-called"));
      }
    });
  });
}

/** Læs svaret linje for linje. Hver linje er én hændelse som JSON. */
async function streamChat(data, onEvent) {
  const reply = await fetch("api/chat", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
  });
  if (!reply.ok) throw new Error((await reply.json()).error);
  const reader = reply.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return;
    buffer += value;
    const lines = buffer.split("\n");
    buffer = lines.pop();
    for (const line of lines) if (line) onEvent(JSON.parse(line));
  }
}

startOrders();
startRoute();
startRoles();
startSecurity();
startLog();
startChat();
