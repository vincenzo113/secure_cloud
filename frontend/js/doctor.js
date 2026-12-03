// Doctor area: patients, assessments (prediction), confirmed diagnosis, migration requests.

import { api } from "./api.js";
import { h, mount, table, fmtDate, fmtPct, shortId, run, formData, toast } from "./dom.js";
import { parseRecords } from "./features.js";

const V1 = "/api/v1";

export const doctorNav = [
  { href: "#/patients", label: "Pazienti" },
  { href: "#/migrations", label: "Richieste di migrazione" },
];

function patientName(p) {
  return (p.identity && p.identity.name) || h("span", { class: "muted" }, "(solo pseudonimo)");
}

function classBadge(label) {
  return h("span", { class: `badge ${label === "P" ? "warn" : "ok"}` }, label === "P" ? "P · Alzheimer" : "H · Sano");
}

// ---------- patient list ----------
export async function patientsView(root) {
  const PAGE = 50;
  let offset = 0;
  const list = h("div");

  async function load() {
    const patients = await api("GET", `${V1}/patients?limit=${PAGE}&offset=${offset}`);
    mount(list,
      table([
        { label: "Pseudonimo", render: (p) => h("a", { href: `#/patients/${p.id}`, class: "mono" }, shortId(p.id)) },
        { label: "Nome", render: patientName },
        { label: "Nascita", render: (p) => (p.identity && p.identity.birth_date) || "—" },
        { label: "Valutazioni", render: (p) => p.assessments },
        { label: "Creato", render: (p) => fmtDate(p.created_at) },
      ], patients, "Nessun paziente: creane uno con il modulo qui sopra."),
      h("div", { class: "pager" },
        h("button", { class: "secondary", disabled: offset === 0, onclick: () => { offset -= PAGE; load(); } }, "← Precedenti"),
        h("button", { class: "secondary", disabled: patients.length < PAGE, onclick: () => { offset += PAGE; load(); } }, "Successivi →")));
  }

  const form = h("form", {
    class: "inline",
    onsubmit: async (e) => {
      e.preventDefault();
      const { name, birth_date } = formData(form);
      const identity = {};
      if (name.trim()) identity.name = name.trim();
      if (birth_date) identity.birth_date = birth_date;
      const created = await run(form.querySelector("button"), () => api("POST", `${V1}/patients`, { identity }),
        "Paziente creato");
      if (created) location.hash = `#/patients/${created.id}`;
    },
  },
    h("label", {}, "Nome (facoltativo)", h("input", { name: "name", maxlength: "200", autocomplete: "off" })),
    h("label", {}, "Data di nascita (facoltativa)", h("input", { name: "birth_date", type: "date" })),
    h("button", { type: "submit" }, "Nuovo paziente"));

  mount(root,
    h("h1", {}, "I miei pazienti"),
    h("section", { class: "card" }, h("h2", {}, "Nuovo paziente"), form),
    h("section", { class: "card" }, list));
  await load();
}

// ---------- patient detail ----------
export async function patientDetailView(root, patientId) {
  const [patient, assessments, doctors] = await Promise.all([
    api("GET", `${V1}/patients/${patientId}`),
    api("GET", `${V1}/patients/${patientId}/assessments`),
    api("GET", `${V1}/doctors`),
  ]);
  const rerender = () => patientDetailView(root, patientId);

  mount(root,
    h("p", {}, h("a", { href: "#/patients" }, "← Pazienti")),
    h("h1", {}, "Paziente ", h("span", { class: "mono" }, shortId(patient.id))),
    h("section", { class: "card grid2" },
      h("div", {}, h("div", { class: "muted" }, "Nome"), h("div", {}, patientName(patient))),
      h("div", {}, h("div", { class: "muted" }, "Data di nascita"), h("div", {}, (patient.identity && patient.identity.birth_date) || "—")),
      h("div", {}, h("div", { class: "muted" }, "Pseudonimo"), h("div", { class: "mono" }, patient.id)),
      h("div", {}, h("div", { class: "muted" }, "Creato"), h("div", {}, fmtDate(patient.created_at)))),
    newAssessmentCard(patientId, rerender),
    h("section", { class: "card" },
      h("h2", {}, "Valutazioni"),
      table([
        { label: "Data", render: (a) => fmtDate(a.created_at) },
        { label: "Predizione", render: (a) => classBadge(a.class) },
        { label: "Confidenza", render: (a) => fmtPct(a.confidence) },
        { label: "P(Alzheimer)", render: (a) => fmtPct(a.prob_P) },
        { label: "Modello", render: (a) => a.model_version },
        { label: "Diagnosi confermata", render: (a) => confirmCell(a) },
      ], assessments, "Nessuna valutazione.")),
    migrationCard(patientId, doctors));
}

function confirmCell(a) {
  const current = a.confirmed_diagnosis;
  const cell = h("div", { class: "row" });
  const set = (label) => async (e) => {
    const updated = await run(e.target, () =>
      api("PUT", `${V1}/assessments/${a.id}/confirmed-diagnosis`, { label }), "Diagnosi registrata");
    if (updated) { a.confirmed_diagnosis = updated.confirmed_diagnosis; cell.replaceWith(confirmCell(a)); }
  };
  mount(cell,
    current ? classBadge(current.label) : h("span", { class: "muted" }, "da confermare"),
    h("button", { class: "small secondary", title: "Confermata sana", onclick: set("H") }, "H"),
    h("button", { class: "small secondary", title: "Confermata Alzheimer", onclick: set("P") }, "P"));
  return cell;
}

function newAssessmentCard(patientId, done) {
  const textarea = h("textarea", { rows: 6, spellcheck: "false",
    placeholder: "Incolla qui il CSV (intestazione + riga, come dataset/data.csv) oppure un JSON {\"air_time1\": 5160, …}" });
  const picker = h("select", { hidden: true });
  let records = [];

  function parse() {
    picker.hidden = true;
    try {
      records = parseRecords(textarea.value);
    } catch (err) { records = []; return err.message; }
    if (records.length > 1) {
      mount(picker, records.map((r, i) => h("option", { value: String(i) }, String(r.label))));
      picker.hidden = false;
    }
    return null;
  }

  const file = h("input", {
    type: "file", accept: ".csv,.json,text/csv,application/json",
    onchange: async () => {
      if (!file.files[0]) return;
      if (file.files[0].size > 2 * 1024 * 1024) { toast("File troppo grande (max 2 MB)", "error"); return; }
      textarea.value = await file.files[0].text();
      const err = parse();
      if (err) toast(err, "error");
      else toast(`${records.length} record letti${records.length > 1 ? ": scegli quale valutare" : ""}`);
    },
  });
  textarea.addEventListener("change", parse);

  const submit = h("button", {
    onclick: async () => {
      const err = parse();
      if (err) { toast(err, "error"); return; }
      const rec = records[Number(picker.value) || 0];
      const a = await run(submit, () => api("POST", `${V1}/patients/${patientId}/assessments`, { features: rec.features }));
      if (!a) return;
      await done();   // reloads the page with the new assessment in the table, then shows the outcome
      toast(`Predizione: ${a.class === "P" ? "Alzheimer (P)" : "sano (H)"} — confidenza ${fmtPct(a.confidence)}`,
        a.class === "P" ? "error" : "ok");
    },
  }, "Esegui predizione");

  return h("section", { class: "card" },
    h("h2", {}, "Nuova valutazione (test DARWIN)"),
    h("p", { class: "muted" }, "Carica il record completo con le 450 feature dei 25 task di scrittura."),
    h("div", { class: "row" }, file, picker),
    textarea,
    h("div", { class: "row" }, submit));
}

function migrationCard(patientId, doctors) {
  if (!doctors.length) return null;
  const form = h("form", {
    class: "inline",
    onsubmit: async (e) => {
      e.preventDefault();
      const { to_doctor_id } = formData(form);
      await run(form.querySelector("button"), () =>
        api("POST", `${V1}/patients/${patientId}/migration-requests`, { to_doctor_id }),
        "Richiesta inviata: sarà valutata da un amministratore");
    },
  },
    h("label", {}, "Trasferisci a",
      h("select", { name: "to_doctor_id", required: true }, doctors.map((d) => h("option", { value: d.id }, d.display_name)))),
    h("button", { type: "submit", class: "secondary" }, "Richiedi migrazione"));
  return h("section", { class: "card" }, h("h2", {}, "Migrazione del paziente"), form);
}

// ---------- my migration requests ----------
export async function myMigrationsView(root) {
  const reqs = await api("GET", `${V1}/migration-requests`);
  mount(root,
    h("h1", {}, "Richieste di migrazione"),
    h("section", { class: "card" }, table([
      { label: "Paziente", render: (r) => h("a", { href: `#/patients/${r.patient_id}`, class: "mono" }, shortId(r.patient_id)) },
      { label: "Destinatario", render: (r) => r.to_doctor.display_name },
      { label: "Stato", render: (r) => statusBadge(r.status) },
      { label: "Richiesta", render: (r) => fmtDate(r.requested_at) },
      { label: "Decisa", render: (r) => fmtDate(r.decided_at) },
      { label: "", render: (r) => r.status === "pending"
          ? h("button", { class: "small secondary", onclick: async (e) => {
              if (await run(e.target, () => api("POST", `${V1}/migration-requests/${r.id}/cancel`), "Richiesta annullata")) {
                myMigrationsView(root);
              }
            } }, "Annulla")
          : "" },
    ], reqs, "Nessuna richiesta.")));
}

export function statusBadge(status) {
  const kind = { pending: "info", approved: "ok", rejected: "warn", cancelled: "", succeeded: "ok", failed: "warn",
                 queued: "info", running: "info", candidate: "info", ok: "ok", retraining_recommended: "warn" }[status];
  return h("span", { class: `badge ${kind || ""}` }, status);
}
