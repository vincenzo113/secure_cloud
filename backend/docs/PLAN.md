# Piano di lavoro del backend

Documento scritto prima dell'implementazione, come richiesto dal punto 10.1 del prompt. Contiene le milestone,
lo schema dei tre database con utenti e privilegi e le ipotesi riportate in `DECISIONS.md`.

**Stato**: piano confermato, con le correzioni elencate in fondo (§5) già integrate nel testo.

## 1. Stato di partenza rilevato

- Python 3.12.10 disponibile; il `venv/` alla radice contiene già numpy, pandas, scikit-learn (servono solo al job
  di retraining). Il backend avrà un proprio ambiente virtuale `backend/.venv` con le sole dipendenze di runtime.
- **PostgreSQL non è installato** sulla macchina (nessun servizio, nessun `psql`). Serve dalla milestone (b) in poi.
- `git` non è nel `PATH` della shell.
- `model.json` (v1): SVM rbf, 82 support vector, 90 colonne di input, `holdout_accuracy` = 0.7308. **Non contiene un
  hash**: l'hash SHA-256 atteso viene fornito dalla configurazione (vedi §4.3).
- Alla radice ci sono già un `Dockerfile` segnaposto (`FROM scratch`) e `.github/workflows/container-scan.yml`.
  Restano come sono: il vincolo è solo non crearne di nuovi (nessun Dockerfile, compose, manifest o config NGINX
  prodotti da questo lavoro).

## 2. Milestone

| # | Contenuto | Verifica a fine milestone |
|---|---|---|
| a | Scheletro `backend/`, `config.py` (pydantic-settings), app factory, middleware (request id, log JSON, header di sicurezza, CORS, limite del body), `/healthz`, `/readyz`, `/version`, `.env.example`, requirements | pytest sugli endpoint di stato; avvio con `uvicorn` |
| b | Engine async per i 3 DB, modelli ORM, 3 catene Alembic, `scripts/setup_db.py` (database, utenti, privilegi, trigger append-only) | migrazioni applicate; test "UPDATE/DELETE su log_db falliscono" |
| c | Argon2id, JWT + refresh token ruotati, logout/revoca, lock dopo N fallimenti, rate limit login, `require_role`, `create_admin.py` | test su token scaduti/manomessi/revocati, lock, messaggio d'errore unico |
| d | `app/ml`: caricamento una tantum, verifica hash, array precalcolati (incl. ‖sv‖²), inferenza NumPy; schema delle 450 feature con range | test di parità con `test_predictions.csv` (1e-9), test < 10 ms, avvio con file corrotto → errore |
| e | Pazienti (pseudonimo, PII cifrate), valutazioni + predizione sincrona, diagnosi confermata, richieste di migrazione, audit | test BOLA (404), validazione (422, nulla salvato), p95 `POST /assessments` < 300 ms |
| f | Admin: account medici, approvazione migrazioni, metriche aggregate, stato del modello e soglia "retraining consigliato", export pseudonimizzato | test "admin non vede mai dati individuali", medico su admin → 403 |
| g | Job `python -m app.jobs.retrain`, registro dei modelli, `GET /admin/models`, `approve`, avvio della versione configurata | candidato peggiore → `rejected`; valido → registrato con hash corretto; i file di `model_training/results/` sono identici (hash) prima e dopo un retraining |
| h | Hardening, `simulate_patients.py`, copertura ≥ 80%, `API.md`, `SECURITY.md`, `RUNBOOK.md`, `DECISIONS.md`, registro delle scelte con l'AI, export OpenAPI | Definition of Done (§11 del prompt) |

## 3. Schema dei database

Convenzioni: chiavi primarie UUID v4 generate dall'applicazione (non enumerabili), timestamp `timestamptz` in UTC,
nessuna foreign key fra database diversi (gli id dei medici in `patients_db` sono riferimenti logici verificati dal
service layer). Nessuna cancellazione fisica di account, pazienti o valutazioni.

### 3.1 `credentials_db`

**`accounts`**
| Colonna | Tipo | Note |
|---|---|---|
| `id` | uuid PK | `sub` del JWT |
| `username` | text UNIQUE | normalizzato in minuscolo |
| `display_name` | text | mostrato all'admin nelle migrazioni |
| `role` | text CHECK in (`doctor`,`admin`) | |
| `password_hash` | text | Argon2id (stringa PHC) |
| `must_change_password` | bool | true dopo creazione/reset |
| `is_active` | bool | disattivazione al posto della cancellazione |
| `failed_login_count` | int | contatore in DB (istanze stateless) |
| `locked_until` | timestamptz NULL | blocco temporaneo |
| `password_changed_at` | timestamptz | i token emessi prima vengono rifiutati |
| `created_at`, `updated_at` | timestamptz | |
| `created_by` | uuid NULL | admin che ha creato l'account |

**`refresh_tokens`**
| Colonna | Tipo | Note |
|---|---|---|
| `id` | uuid PK | |
| `account_id` | uuid FK → accounts | indice |
| `token_hash` | bytea UNIQUE | SHA-256 del token opaco (256 bit casuali); il token in chiaro non è mai salvato |
| `family_id` | uuid | catena di rotazione; indice. Riuso di un token già ruotato → revoca dell'intera famiglia |
| `issued_at`, `expires_at` | timestamptz | |
| `revoked_at` | timestamptz NULL | |
| `replaced_by` | uuid NULL | token successivo nella rotazione |

**`revoked_access_tokens`** — `jti` uuid, `account_id` uuid, `expires_at` timestamptz.
Indice unico su `jti` (la chiave primaria, usata dal controllo a ogni richiesta autenticata) e indice su
`expires_at` per la pulizia. Il logout revoca il refresh token e mette il `jti` dell'access token in questa lista;
le righe con `expires_at` passato non servono più (il token è comunque scaduto) e vengono cancellate: a ogni
logout l'API elimina in modo opportunistico un lotto limitato di righe scadute (`DELETE … WHERE jti IN (SELECT jti …
WHERE expires_at < now() LIMIT n)`), e `scripts/cleanup_tokens.py` fa la pulizia completa (anche di `refresh_tokens` e `login_attempts`
scaduti) ed è pensato per essere schedulato.

**`login_attempts`** — `id` bigserial PK, `username` text, `client_ip` inet, `attempted_at` timestamptz,
`success` bool. Indici `(client_ip, attempted_at)` e `(username, attempted_at)`. Base del rate limiting sul login
(finestra scorrevole contata in DB, quindi coerente fra più repliche).

Privilegi `cred_app`: `SELECT, INSERT, UPDATE` su `accounts`, `refresh_tokens`; `SELECT, INSERT, DELETE` su
`revoked_access_tokens` e `login_attempts` (DELETE solo per la pulizia delle righe scadute); `USAGE` sulle sequenze.
Nessun `DELETE` su `accounts`.

### 3.2 `patients_db`

**`patients`**
| Colonna | Tipo | Note |
|---|---|---|
| `id` | uuid PK | **è lo pseudonimo** esposto dall'API |
| `owner_doctor_id` | uuid | indice; mai restituito nelle risposte |
| `identity_enc` | bytea NULL | JSON `{name, birth_date}` cifrato AES-256-GCM, con id della chiave (rotazione) |
| `created_at`, `updated_at` | timestamptz | |

**`assessments`** (valutazione + predizione + diagnosi confermata: relazione 1:1, una sola riga)
| Colonna | Tipo | Note |
|---|---|---|
| `id` | uuid PK | |
| `patient_id` | uuid FK → patients | indice `(patient_id, created_at)` |
| `created_by` | uuid | medico che ha inserito il test |
| `features` | double precision[] | 450 valori nell'ordine canonico delle colonne DARWIN; CHECK `cardinality = 450` |
| `feature_schema_version` | smallint | permette di cambiare l'ordine/il set di colonne in futuro |
| `predicted_class` | char(1) CHECK in (H,P) | |
| `prob_p`, `decision`, `confidence` | double precision | |
| `model_version` | text | indice `(model_version, confirmed_at)` per il monitoraggio |
| `inference_ms`, `latency_ms` | real | latenza di inferenza e della richiesta, per p50/p95 |
| `created_at` | timestamptz | indice per le finestre temporali |
| `confirmed_class` | char(1) NULL CHECK in (H,P) | diagnosi dopo la visita |
| `confirmed_at`, `confirmed_by` | timestamptz / uuid NULL | |

**`migration_requests`**
| Colonna | Tipo | Note |
|---|---|---|
| `id` | uuid PK | |
| `patient_id` | uuid FK → patients | indice unico parziale: una sola richiesta `pending` per paziente |
| `from_doctor_id`, `to_doctor_id` | uuid | |
| `status` | text CHECK in (`pending`,`approved`,`rejected`,`cancelled`) | |
| `requested_at`, `decided_at` | timestamptz | |
| `decided_by` | uuid NULL | admin |

**`model_versions`** (registro dei modelli)
| Colonna | Tipo | Note |
|---|---|---|
| `version` | text PK | `v1`, `v2`, … |
| `artifact_path` | text | relativo a `MODEL_STORE_DIR` |
| `sha256` | char(64) | |
| `status` | text CHECK in (`candidate`,`rejected`,`approved`) | |
| `metrics` | jsonb | metriche di training + confronto sull'hold-out fisso |
| `parent_version` | text NULL | versione attiva al momento del retraining |
| `retrain_job_id` | uuid NULL | |
| `created_at`, `approved_at`, `approved_by` | | |

**`retrain_jobs`** — `id` uuid PK, `requested_by` uuid, `status` (`queued`,`running`,`succeeded`,`failed`),
`requested_at`, `started_at`, `finished_at`, `result_version` text NULL, `error` text NULL (senza dati clinici).
Il job prende la riga con `SELECT … FOR UPDATE SKIP LOCKED` (nessun lavoro duplicato anche con più lanci).

Privilegi `patients_app`: `SELECT, INSERT, UPDATE` su tutte le tabelle, nessun `DELETE`.
Privilegi `retrain_job` (quarto utente, usato solo dal job): **scrittura solo** su `retrain_jobs` e
`model_versions` (`SELECT, INSERT, UPDATE`); in lettura soltanto le colonne `id, features,
feature_schema_version, confirmed_class` di `assessments`. Nessun altro privilegio: non può leggere `patients` né
le PII, non può scrivere in nessun'altra tabella.

### 3.3 `log_db` (append-only)

**`audit_events`** — `id` bigserial PK, `ts`, `request_id`, `actor_id` uuid NULL, `actor_role`, `action`
(es. `assessment.create`, `admin.account.disable`), `resource_type`, `resource_id` (uuid pseudonimo),
`outcome` (`success`,`denied`,`not_found`,`invalid`,`error`), `client_ip`, `details` jsonb (mai dati clinici).
Indici `ts`, `(actor_id, ts)`.

**`operational_events`** — `id`, `ts`, `instance_id`, `level`, `event_type` (`startup`, `model_loaded`,
`model_retraining_recommended`, `retrain_started`, `retrain_finished`, …), `details` jsonb. Indice `(event_type, ts)`.

**`request_metrics`** — `id`, `ts`, `request_id`, `instance_id`, `method`, `route` (template, mai l'URL con
id), `status_code`, `latency_ms`. Base del tasso di errore in `/admin/metrics`. Indice `ts`.

**`resource_status`** — `id`, `ts`, `instance_id`, `component`, `status`, `details`. Tabella prevista dal report
per lo stato delle risorse; dal backend viene scritta solo all'avvio e allo spegnimento (il polling agent è WP3).

Privilegi `log_app`: solo `INSERT, SELECT` + `USAGE` sulle sequenze; `TRUNCATE` revocato. In più un trigger
`BEFORE UPDATE OR DELETE` che solleva un'eccezione, così il log resta append-only anche per l'owner.

### 3.4 Ruoli PostgreSQL

| Utente | Uso | Note |
|---|---|---|
| `sc_migrator` | solo Alembic e `setup_db.py` | owner degli schemi, **non** superuser |
| `cred_app`, `patients_app`, `log_app` | API | un database ciascuno, `CONNECT` revocato sugli altri |
| `retrain_job` | job di retraining | scrive solo `retrain_jobs` e `model_versions`; gli eventi operativi del job in `log_db` passano dalla connessione `log_app` (utente diverso, solo `INSERT`/`SELECT`) |

`setup_db.py` usa una sola volta il superuser locale (password chiesta a terminale o da variabile d'ambiente,
mai salvata) per creare database e ruoli; crea anche i database `*_test` per i test.

## 4. Scelte principali (finiranno in `DECISIONS.md`)

### 4.1 API e validazione
- Input della valutazione: `{"features": {"air_time1": 5160, …}}` con esattamente le 450 chiavi DARWIN
  (`extra="forbid"`), valori `float` finiti. Range plausibili generati una volta da `dataset/data.csv` in
  `app/ml/feature_schema.json` (ordine delle colonne + limiti): limite inferiore 0 per le colonne sempre ≥ 0,
  altrimenti `min − 10·(max−min)`; limite superiore `max + 10·(max−min)`. Body massimo 64 KB.
- Paziente di un altro medico → 404; medico su endpoint admin → 403; admin su endpoint clinici → 403
  (gli endpoint clinici sono `require_role("doctor")`).

### 4.2 Autenticazione
- Access token JWT HS256 (15 min) con `sub, role, exp, iat, jti`, segreto da `JWT_SECRET`; `kid` nell'header
  per la rotazione (`JWT_PREVIOUS_SECRETS` accettati solo in verifica).
- Ogni richiesta autenticata verifica in DB: account attivo, `iat` ≥ `password_changed_at`, `jti` non revocato.
  Costa una query su `credentials_db` (~1 ms) e rende la revoca immediata su tutte le repliche.
- Account con `must_change_password` può usare solo `change-password`, `me` e `logout`.
- Lock: 5 fallimenti consecutivi → 15 minuti; rate limit login: 10 tentativi/minuto per IP e per username.
  Tutti i valori sono configurabili.

### 4.3 Modello
- Artefatti in `MODEL_STORE_DIR/<versione>/model.json`, con `MODEL_STORE_DIR` = `backend/models/` di default.
  La v1 viene copiata da `model_training/results/` (che resta intatto) da `scripts/register_model.py` e registrata
  nel registro con il suo hash.
- Versione attiva = `MODEL_VERSION` + `MODEL_SHA256` (hash atteso, da configurazione). All'avvio: file mancante,
  hash diverso, JSON non valido o `model_version` diverso da `MODEL_VERSION` → il processo non parte.
- `approve` cambia solo lo stato nel registro; la promozione e il rollback si fanno cambiando le due variabili
  e riavviando (in WP3 diventerà un rolling update).

### 4.4 Monitoraggio e retraining
- Stato del modello calcolato su richiesta dai casi confermati della versione attiva: accuracy, sensibilità,
  specificità complessive e sulle ultime `MONITOR_WINDOW` (default 50) diagnosi confermate. "Retraining consigliato"
  se gli errori superano `MONITOR_MAX_ERRORS` oppure l'accuracy sulla finestra scende sotto `MONITOR_MIN_ACCURACY`
  (con almeno `MONITOR_MIN_SAMPLES` casi). Alla transizione verso questo stato si scrive un evento in `log_db`
  (controllando l'ultimo evento, così più repliche non lo duplicano).
- `POST /admin/models/retrain` inserisce un job `queued` e lancia `python -m app.jobs.retrain --job-id …` come
  processo separato (launcher configurabile; `RETRAIN_LAUNCHER=none` lascia il job in coda per un'esecuzione
  manuale o, in WP3, per un Job Kubernetes).
- **Niente undersampling né nuovo split.** Training = `dev_set.csv` così com'è + casi confermati (senza id, quindi
  pseudonimizzati), esclusi quelli il cui vettore di feature coincide con un record dell'hold-out. Confronto sempre
  su `holdout_set.csv` così com'è. Il job non chiama `train_svm.main()` (che rifarebbe bilanciamento e split) ma
  compone i passi: `task_selection.select_tasks` → `svm_model.tune_svm` → `fit_final_model` → `fit_platt` →
  valutazione sull'hold-out → `export_model`.
- **Nessuna scrittura in `model_training/results/`.** Il job legge prima i due CSV di input dai percorsi originali,
  poi reindirizza in memoria (attributi del modulo `config`, nessun file modificato) `MODEL_VERSION` e tutti i
  percorsi di output: `RESULTS_DIR`, `FIGURES_DIR`, `MODEL_PATH`, `LOG_PATH`, `DEV_PATH`, `HOLDOUT_PATH`,
  `DROPPED_PATH` → `backend/models/<versione>/` (figure in `backend/models/<versione>/figures/`). Le funzioni con
  default legati al momento dell'import (es. `export_model(path=config.MODEL_PATH)`) ricevono il percorso
  esplicitamente. Un test confronta l'hash SHA-256 di ogni file di `model_training/results/` prima e dopo un
  retraining.
- Il candidato è `rejected` se l'accuracy sull'hold-out è minore di quella del modello attivo (a parità di
  accuracy → ROC-AUC come spareggio: non deve essere peggiore). Dipendenze del job in `requirements-retrain.txt`,
  separate dal runtime.
- Con il simulatore basato sull'hold-out, i casi confermati della demo sono tutti record dell'hold-out e quindi
  vengono esclusi: il retraining della demo riaddestra di fatto sul solo `dev_set.csv` e produce un modello
  praticamente uguale a v1 (vedi `DECISIONS.md`).

### 4.5 Ambiente
- Windows: Gunicorn non funziona su Windows, quindi in locale `uvicorn --workers N`.
- Runtime: fastapi, uvicorn, pydantic-settings, sqlalchemy[asyncio], asyncpg, alembic, argon2-cffi, pyjwt,
  cryptography, numpy (versioni fissate). Dev: pytest, pytest-asyncio, httpx, pytest-cov.
- I test di integrazione usano i database `*_test` sullo stesso PostgreSQL locale.

## 5. Correzioni richieste in fase di conferma

1. Il retraining non scrive in `model_training/results/`: oltre a `MODEL_VERSION` vengono reindirizzati in memoria
   tutti i percorsi di output di `config` verso `backend/models/<versione>/`; test sugli hash dei file → §4.4.
2. Il retraining non rifà undersampling e split: `dev_set.csv` + casi confermati non presenti nell'hold-out,
   confronto su `holdout_set.csv` così com'è → §4.4.
3. Annotato in `DECISIONS.md` che il retraining della demo produce un modello praticamente uguale a v1.
4. `Dockerfile` e `.github/workflows/container-scan.yml` restano come sono → §1.
5. `revoked_access_tokens`: indice su `jti` e cancellazione delle righe scadute; `retrain_job` scrive solo in
   `retrain_jobs` e `model_versions` → §3.1, §3.2, §3.4.
