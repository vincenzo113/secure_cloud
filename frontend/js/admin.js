// Admin area: doctor accounts, migration approvals, model monitoring / retraining, pseudonymized export.
// No view shows clinical data of a single patient (the API does not return any).

import { api } from "./api.js";
import { h, mount, table, fmtDate, fmtPct, shortId, run, formData, toast } from "./dom.js";
import { statusBadge } from "./doctor.js";

const A = "/api/v1/admin";

export const adminNav = [
  { href: "#/admin/doctors", label: "Medici" },
  { href: "#/admin/migrations", label: "Migrazioni" },
  { href: "#/admin/model", label: "Modello" },
  { href: "#/admin/metrics", label: "Metriche" },
];

function passwordNotice(title, res) {
  return h("div", { class: "result info" },
    h("strong", {}, title),
    h("p", {}, "Password temporanea di ", h("b", {}, res.account.username), " (mostrata una sola volta, da cambiare al primo accesso):"),
    h("code", { class: "secret" }, res.temporary_password));
}

// ---------- doctors ----------
export async function doctorsView(root) {
  const notice = h("div");
  const list = h("div");

  async function load() {
    const doctors = await api("GET", `${A}/doctors`);
    const action = (label, path, msg, cls = "secondary") => (d) =>
      h("button", { class: `small ${cls}`, onclick: async (e) => {
        if (path === "reset-password" && !confirm(`Reimpostare la password di ${d.username}?`)) return;
        const res = await run(e.target, () => api("POST", `${A}/doctors/${d.id}/${path}`), msg);
        if (res && res.temporary_password) mount(notice, passwordNotice("Password reimpostata", res));
        if (res) load();
      } }, label);
    mount(list, table([
      { label: "Username", render: (d) => d.username },
      { label: "Nome", render: (d) => d.display_name },
      { label: "Stato", render: (d) => h("span", { class: "row" },
          d.is_active ? statusBadge("ok") : h("span", { class: "badge" }, "disattivato"),
          d.locked ? h("span", { class: "badge warn" }, "bloccato") : null,
          d.must_change_password ? h("span", { class: "badge info" }, "password temporanea") : null) },
      { label: "Creato", render: (d) => fmtDate(d.created_at) },
      { label: "", render: (d) => h("span", { class: "row" },
          d.is_active ? action("Disattiva", "deactivate", "Account disattivato", "danger")(d)
                      : action("Riattiva", "reactivate", "Account riattivato")(d),
          action("Reset password", "reset-password", null)(d)) },
    ], doctors, "Nessun medico registrato."));
  }

  const form = h("form", {
    class: "inline",
    onsubmit: async (e) => {
      e.preventDefault();
      const body = formData(form);
      const res = await run(form.querySelector("button"), () => api("POST", `${A}/doctors`, body), "Medico creato");
      if (res) { form.reset(); mount(notice, passwordNotice("Account creato", res)); load(); }
    },
  },
    h("label", {}, "Username", h("input", { name: "username", required: true, minlength: "3", maxlength: "64", autocomplete: "off" })),
    h("label", {}, "Nome visualizzato", h("input", { name: "display_name", required: true, maxlength: "128" })),
    h("button", { type: "submit" }, "Crea medico"));

  mount(root,
    h("h1", {}, "Account dei medici"),
    h("section", { class: "card" }, h("h2", {}, "Nuovo medico"), form, notice),
    h("section", { class: "card" }, list));
  await load();
}

// ---------- migrations ----------
export async function adminMigrationsView(root, status = "pending") {
  const reqs = await api("GET", `${A}/migration-requests?status=${encodeURIComponent(status)}`);
  const decide = (r, what) => async (e) => {
    if (await run(e.target, () => api("POST", `${A}/migration-requests/${r.id}/${what}`),
      what === "approve" ? "Migrazione approvata" : "Migrazione rifiutata")) adminMigrationsView(root, status);
  };
  const filter = h("select", { onchange: () => adminMigrationsView(root, filter.value) },
    ["pending", "approved", "rejected", "cancelled"].map((s) => h("option", { value: s, selected: s === status }, s)));
  mount(root,
    h("h1", {}, "Richieste di migrazione"),
    h("section", { class: "card" },
      h("div", { class: "row" }, h("label", {}, "Stato ", filter)),
      table([
        { label: "Paziente (pseudonimo)", render: (r) => h("span", { class: "mono" }, shortId(r.patient_id)) },
        { label: "Da", render: (r) => r.from_doctor.display_name },
        { label: "A", render: (r) => r.to_doctor.display_name },
        { label: "Stato", render: (r) => statusBadge(r.status) },
        { label: "Richiesta", render: (r) => fmtDate(r.requested_at) },
        { label: "", render: (r) => r.status === "pending" ? h("span", { class: "row" },
            h("button", { class: "small", onclick: decide(r, "approve") }, "Approva"),
            h("button", { class: "small danger", onclick: decide(r, "reject") }, "Rifiuta")) : "" },
      ], reqs, "Nessuna richiesta in questo stato.")));
}

// ---------- model ----------
function perfTable(perf) {
  return h("dl", { class: "kv" },
    ["n", "accuracy", "sensitivity", "specificity", "errors", "tp", "tn", "fp", "fn"].flatMap((k) => [
      h("dt", {}, k),
      h("dd", {}, ["accuracy", "sensitivity", "specificity"].includes(k) ? fmtPct(perf[k]) : String(perf[k] ?? "—")),
    ]));
}

export async function modelView(root) {
  const [status, models, jobs] = await Promise.all([
    api("GET", `${A}/model/status`), api("GET", `${A}/models`), api("GET", `${A}/retrain-jobs`),
  ]);
  const retrainBtn = h("button", { onclick: async () => {
    if (await run(retrainBtn, () => api("POST", `${A}/models/retrain`), "Retraining avviato")) modelView(root);
  } }, "Avvia retraining");

  mount(root,
    h("h1", {}, "Modello"),
    h("section", { class: "card" },
      h("h2", {}, "Modello attivo ", h("span", { class: "mono" }, status.model_version), " ", statusBadge(status.state)),
      status.reasons.length ? h("ul", { class: "warn-list" }, status.reasons.map((r) => h("li", {}, r))) : null,
      h("p", { class: "muted mono" }, `SHA-256 ${status.sha256}`),
      h("div", { class: "grid2" },
        h("div", {}, h("h3", {}, "Tutti i casi confermati"), perfTable(status.overall)),
        h("div", {}, h("h3", {}, `Ultimi ${status.thresholds.window} casi`), perfTable(status.window)))),
    h("section", { class: "card" },
      h("h2", {}, "Versioni registrate"),
      table([
        { label: "Versione", render: (m) => h("span", { class: "mono" }, m.version, m.active ? " (attiva)" : "") },
        { label: "Stato", render: (m) => statusBadge(m.status) },
        { label: "Accuracy hold-out", render: (m) => fmtPct(m.metrics && m.metrics.accuracy) },
        { label: "Creata", render: (m) => fmtDate(m.created_at) },
        { label: "Approvata", render: (m) => fmtDate(m.approved_at) },
        { label: "", render: (m) => m.status === "candidate"
            ? h("button", { class: "small", onclick: async (e) => {
                if (await run(e.target, () => api("POST", `${A}/models/${m.version}/approve`),
                  "Versione approvata: diventa attiva al prossimo rilascio")) modelView(root);
              } }, "Approva")
            : "" },
      ], models)),
    h("section", { class: "card" },
      h("div", { class: "row spread" }, h("h2", {}, "Job di retraining"),
        h("span", { class: "row" },
          h("button", { class: "secondary", onclick: () => modelView(root) }, "Aggiorna"), retrainBtn)),
      table([
        { label: "Job", render: (j) => h("span", { class: "mono" }, shortId(j.id)) },
        { label: "Stato", render: (j) => statusBadge(j.status) },
        { label: "Richiesto", render: (j) => fmtDate(j.requested_at) },
        { label: "Terminato", render: (j) => fmtDate(j.finished_at) },
        { label: "Versione prodotta", render: (j) => j.result_version || "—" },
        { label: "Errore", render: (j) => j.error || "" },
      ], jobs, "Nessun job.")),
    h("section", { class: "card" },
      h("h2", {}, "Dati di training"),
      h("p", { class: "muted" }, "CSV dei soli casi con diagnosi confermata, con l'id del paziente sostituito da un HMAC."),
      exportButton()));
}

function exportButton() {
  const btn = h("button", { class: "secondary", onclick: async () => {
    const res = await run(btn, () => api("GET", `${A}/training-data/export`, null, { blob: true }));
    if (!res) return;
    const url = URL.createObjectURL(res.blob);
    const a = h("a", { href: url, download: "training_data.csv" });
    document.body.append(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    toast(`Esportati ${res.headers.get("x-record-count") ?? "?"} record`);
  } }, "Scarica CSV");
  return btn;
}

// ---------- metrics ----------
export async function metricsView(root, hours = 24) {
  const m = await api("GET", `${A}/metrics?hours=${hours}`);
  const lat = m.latency_ms || {};
  const req = m.requests || {};
  const stat = (label, value) => h("div", { class: "stat" }, h("div", { class: "value" }, value), h("div", { class: "muted" }, label));
  const sel = h("select", { onchange: () => metricsView(root, Number(sel.value)) },
    [1, 24, 24 * 7, 24 * 30].map((v) => h("option", { value: String(v), selected: v === hours },
      v < 24 ? `${v} ora` : `${v / 24} giorni`.replace(/^1 giorni$/, "24 ore"))));
  const fmtMs = (v) => (v == null ? "—" : `${Number(v).toFixed(Number(v) < 1 ? 2 : 1)} ms`);

  mount(root,
    h("div", { class: "row spread" }, h("h1", {}, "Metriche di servizio"), h("label", {}, "Periodo ", sel)),
    h("p", { class: "muted" }, `Generate ${fmtDate(m.generated_at)}`),
    h("section", { class: "stats" },
      stat("Predizioni", m.predictions_total),
      stat("Diagnosi confermate", m.confirmed_total),
      stat("Richieste HTTP", req.total ?? "—"),
      stat("Errori 5xx", `${req.server_errors ?? "—"} (${fmtPct(req.server_error_rate)})`),
      stat("Latenza richieste p50 / p95", `${fmtMs(lat.request_p50)} / ${fmtMs(lat.request_p95)}`),
      stat("Inferenza p50 / p95", `${fmtMs(lat.inference_p50)} / ${fmtMs(lat.inference_p95)}`)),
    h("section", { class: "card grid2" },
      h("div", {}, h("h3", {}, "Classi predette"),
        h("dl", { class: "kv" }, Object.entries(m.predicted_class_distribution).flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, String(v))]))),
      h("div", {}, h("h3", {}, "Predizioni per versione"),
        h("dl", { class: "kv" }, Object.entries(m.predictions_by_version).flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, String(v))])))));
}
