// Reads a DARWIN record from a CSV (header + one or more rows, same format as dataset/data.csv) or from JSON.
// Columns "ID" and "class" are ignored; the backend validates names, count and ranges of the 450 features.

const IGNORED = new Set(["id", "class"]);

export function parseRecords(text) {
  const src = text.trim();
  if (!src) throw new Error("Nessun dato inserito");
  return src.startsWith("{") || src.startsWith("[") ? fromJson(src) : fromCsv(src);
}

function fromJson(src) {
  let data;
  try { data = JSON.parse(src); } catch { throw new Error("JSON non valido"); }
  const items = Array.isArray(data) ? data : [data];
  return items.map((item, i) => {
    const raw = item && typeof item.features === "object" ? item.features : item;
    return { label: item.ID ?? item.id ?? `record ${i + 1}`, features: clean(raw) };
  });
}

function fromCsv(src) {
  const lines = src.split(/\r?\n/).filter((l) => l.trim());
  if (lines.length < 2) throw new Error("Il CSV deve avere l'intestazione e almeno una riga");
  const sep = lines[0].includes(";") && !lines[0].includes(",") ? ";" : ",";
  const header = lines[0].split(sep).map((c) => c.trim().replace(/^"|"$/g, ""));
  return lines.slice(1).map((line, i) => {
    const values = line.split(sep).map((c) => c.trim().replace(/^"|"$/g, ""));
    if (values.length !== header.length) {
      throw new Error(`Riga ${i + 2}: ${values.length} valori per ${header.length} colonne`);
    }
    const row = Object.fromEntries(header.map((name, j) => [name, values[j]]));
    return { label: row.ID ?? `riga ${i + 1}`, features: clean(row) };
  });
}

function clean(obj) {
  const out = {};
  for (const [k, v] of Object.entries(obj || {})) {
    if (IGNORED.has(k.toLowerCase())) continue;
    const n = typeof v === "number" ? v : Number(v);
    out[k] = v === "" || Number.isNaN(n) ? v : n;   // non-numeric values are sent as-is: the API reports them
  }
  return out;
}
