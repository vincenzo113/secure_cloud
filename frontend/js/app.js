// Entry point: session bootstrap, login / password change and a hash router per role.

import { auth, ops, session } from "./api.js";
import { h, mount, run, formData, toast } from "./dom.js";
import { doctorNav, patientsView, patientDetailView, myMigrationsView } from "./doctor.js";
import { adminNav, doctorsView, adminMigrationsView, modelView, metricsView } from "./admin.js";

const root = document.getElementById("app");
let me = null;

const routes = {
  doctor: [
    [/^#\/patients\/([0-9a-f-]{36})$/, patientDetailView],
    [/^#\/patients$/, patientsView],
    [/^#\/migrations$/, myMigrationsView],
  ],
  admin: [
    [/^#\/admin\/doctors$/, doctorsView],
    [/^#\/admin\/migrations$/, adminMigrationsView],
    [/^#\/admin\/model$/, modelView],
    [/^#\/admin\/metrics$/, metricsView],
  ],
};
const home = { doctor: "#/patients", admin: "#/admin/doctors" };

// ---------- login ----------
function loginView() {
  showTopbar(false);
  const form = h("form", {
    onsubmit: async (e) => {
      e.preventDefault();
      const { username, password } = formData(form);
      const ok = await run(form.querySelector("button"), () => auth.login(username.trim(), password));
      if (ok) start();
    },
  },
    h("label", {}, "Username", h("input", { name: "username", required: true, autocomplete: "username", autofocus: true })),
    h("label", {}, "Password", h("input", { name: "password", type: "password", required: true, autocomplete: "current-password" })),
    h("button", { type: "submit" }, "Accedi"));
  mount(root, h("section", { class: "card narrow" },
    h("h1", {}, "DARWIN"),
    h("p", { class: "muted" }, "Classificazione soggetti sani / pazienti Alzheimer dalla scrittura a mano"),
    form));
}

// ---------- password change (forced on first login, or voluntary) ----------
function changePasswordView(forced) {
  const form = h("form", {
    onsubmit: async (e) => {
      e.preventDefault();
      const { current, next, repeat } = formData(form);
      if (next !== repeat) { toast("Le due password non coincidono", "error"); return; }
      const ok = await run(form.querySelector("button"), () => auth.changePassword(current, next), "Password aggiornata");
      if (ok) start();
    },
  },
    h("label", {}, "Password attuale", h("input", { name: "current", type: "password", required: true, autocomplete: "current-password" })),
    h("label", {}, "Nuova password", h("input", { name: "next", type: "password", required: true, minlength: "12", maxlength: "128", autocomplete: "new-password" })),
    h("label", {}, "Ripeti la nuova password", h("input", { name: "repeat", type: "password", required: true, autocomplete: "new-password" })),
    h("p", { class: "muted" }, "12–128 caratteri, senza lo username, non ripetitiva."),
    h("button", { type: "submit" }, "Cambia password"));
  mount(root, h("section", { class: "card narrow" },
    h("h1", {}, "Cambio password"),
    forced ? h("p", { class: "result info" }, "La password è temporanea: impostane una nuova per continuare.") : null,
    form));
}

// ---------- layout ----------
function showTopbar(visible) {
  document.getElementById("topbar").hidden = !visible;
}

function renderNav() {
  const items = [...(me.role === "admin" ? adminNav : doctorNav), { href: "#/password", label: "Password" }];
  mount(document.getElementById("nav"),
    items.map((i) => h("a", { href: i.href, class: location.hash.startsWith(i.href) ? "active" : "" }, i.label)));
  document.getElementById("user-name").textContent = `${me.display_name} · ${me.role === "admin" ? "amministratore" : "medico"}`;
}

async function refreshServiceStatus() {
  const el = document.getElementById("service-status");
  const [ready, version] = await Promise.all([ops.ready(), ops.version().catch(() => null)]);
  el.textContent = ready.status === "ready" ? `online · modello ${version ? version.model_version : "?"}` : "servizio degradato";
  el.className = `badge ${ready.status === "ready" ? "ok" : "warn"}`;
}

async function route() {
  if (!me) return;
  if (me.must_change_password) { showTopbar(false); changePasswordView(true); return; }
  showTopbar(true);
  const hash = location.hash || home[me.role];
  if (!location.hash) { location.replace(hash); return; }
  renderNav();
  if (hash === "#/password") { changePasswordView(false); return; }
  for (const [re, view] of routes[me.role] || []) {
    const m = hash.match(re);
    if (m) {
      mount(root, h("p", { class: "muted" }, "Caricamento…"));
      try {
        await view(root, ...m.slice(1));
      } catch (err) {
        if (err.status === 401) { session.clear(); me = null; loginView(); return; }
        mount(root, h("section", { class: "card" }, h("h1", {}, "Errore"), h("p", {}, err.message)));
      }
      return;
    }
  }
  location.replace(home[me.role]);
}

async function start() {
  if (!session.get()) { me = null; loginView(); return; }
  try {
    me = await auth.me();
  } catch {
    session.clear(); me = null; loginView(); return;
  }
  refreshServiceStatus();
  route();
}

document.getElementById("logout").addEventListener("click", async () => {
  await auth.logout();
  me = null;
  location.hash = "";
  loginView();
});
window.addEventListener("hashchange", route);
setInterval(() => { if (me) refreshServiceStatus(); }, 30000);
start();
