# Frontend – DARWIN Alzheimer classifier

Single-page app statica (HTML + CSS + JavaScript ES modules), **senza dipendenze e senza build step**: l'immagine
del container ([`Dockerfile`](Dockerfile)) è `alpine:3.25` + il pacchetto `nginx` di Alpine (utente non root, porta 8080) con questi
file copiati dentro e la configurazione di [`nginx/`](nginx/) (`nginx.conf` principale, header di sicurezza e proxy di `/api` verso il servizio `api`). Avvio con
Docker Compose: `backend/docs/RUNBOOK.md` §11.

## Struttura

| File | Contenuto |
|---|---|
| `index.html` | pagina unica, con Content-Security-Policy restrittiva (niente script/stili inline) |
| `js/config.js` | configurazione a runtime (`apiBase`); è l'unico file da sostituire per ambiente (es. ConfigMap) |
| `js/api.js` | client REST: Bearer token in `sessionStorage`, refresh automatico su 401, errori uniformi |
| `js/app.js` | login, cambio password (obbligatorio al primo accesso), router per ruolo |
| `js/doctor.js` | area medico: pazienti, valutazioni DARWIN (predizione), diagnosi confermata, migrazioni |
| `js/admin.js` | area amministratore: account medici, approvazione migrazioni, stato modello, retraining, metriche, export |
| `js/features.js` | lettura del record a 450 feature da CSV (stesso formato di `dataset/data.csv`) o JSON |
| `dev_server.py` | server di sviluppo: file statici + reverse proxy di `/api`, `/healthz`, `/readyz`, `/version` |

## Scelte

- **Stessa origine per pagina e API** (`apiBase: ""`): in locale lo garantisce `dev_server.py`, nel cluster lo farà
  il reverse proxy / Ingress NGINX instradando `/api` al backend. Così non serve CORS.
- I dati dell'API sono inseriti nel DOM solo come testo (`textContent`), mai come HTML.
- Il frontend non fa validazione clinica: nomi, numero e range delle 450 feature li controlla il backend (422).

## Avvio in locale

Con il backend in esecuzione su `127.0.0.1:8000` (vedi `backend/docs/RUNBOOK.md`):

```bash
python3 frontend/dev_server.py --backend http://127.0.0.1:8000 --port 5173
```

e aprire <http://127.0.0.1:5173>. Per inserire una valutazione si può caricare `dataset/data.csv` (o un CSV con
la sola intestazione e una riga): se il file ha più righe si sceglie quale valutare dall'elenco degli `ID`.
