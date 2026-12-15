# Runbook del backend

Comandi per Windows PowerShell, eseguiti dalla cartella `backend/`. Su Linux/macOS: `.venv/bin/python` al posto di
`.venv\Scripts\python.exe`.

## 1. Prerequisiti

- Python ≥ 3.11 (sviluppato con 3.12).
- PostgreSQL 16 o 17 installato e in esecuzione in locale (porta 5432), con la password del superuser `postgres`.
- Il repository con `model_training/results/` (modello v1, `dev_set.csv`, `holdout_set.csv`) e `dataset/data.csv`.

## 2. Installazione (una volta)

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

Ambiente separato del job di retraining (scikit-learn e pandas non entrano mai nell'ambiente dell'API):

```powershell
python -m venv .venv-retrain
.venv-retrain\Scripts\python.exe -m pip install -r requirements-retrain.txt
```

Database, utenti e privilegi (chiede la password di `postgres`, che non viene salvata; crea anche i database
`*_test`; si può rilanciare senza danni):

```powershell
.venv\Scripts\python.exe scripts\setup_db.py
```

Segreti applicativi (JWT, chiave di cifratura dei dati identificativi): generati a caso
e scritti in `.env`, mai stampati; quelli già presenti non vengono toccati.

```powershell
.venv\Scripts\python.exe scripts\generate_secrets.py
```

Schema dei database (come utente owner, mai come utente applicativo):

```powershell
.venv\Scripts\python.exe scripts\migrate.py upgrade
.venv\Scripts\python.exe scripts\migrate.py --test upgrade
```

Modello v1: copiato in `models/v1/`, registrato in `model_versions` e attivato in `.env` (`MODEL_VERSION`,
`MODEL_SHA256`). `model_training/` viene solo letto.

```powershell
.venv\Scripts\python.exe scripts\register_model.py --activate
```

Interprete del job di retraining, da aggiungere a `.env` (percorso assoluto):
`RETRAIN_PYTHON=<percorso>\backend\.venv-retrain\Scripts\python.exe`.

Primo amministratore (password chiesta due volte a terminale; con `--temporary` ne genera una da cambiare al
primo login):

```powershell
.venv\Scripts\python.exe scripts\create_admin.py --username admin --display-name "Amministratore"
```

## 3. Configurazione

Tutta da variabili d'ambiente o da `backend/.env` (le variabili d'ambiente hanno la precedenza). L'elenco completo
con i commenti è in [`.env.example`](../.env.example). Le principali:

| Variabile | Note |
|---|---|
| `APP_ENV` | `production` (default), `development`, `test` |
| `DOCS_ENABLED` | `/docs`, `/redoc`, `/openapi.json` (default `false`) |
| `CORS_ORIGINS` | origini ammesse, separate da virgola (default nessuna) |
| `HSTS_ENABLED` | `true` quando il servizio è raggiungibile solo in HTTPS |
| `DB_*`, `*_PASSWORD` | connessione ai tre database; password scritte da `setup_db.py` |
| `MODEL_VERSION`, `MODEL_SHA256`, `MODEL_STORE_DIR` | modello attivo e hash atteso |
| `JWT_SECRET`, `JWT_KEY_ID`, `JWT_PREVIOUS_SECRETS` | firma dei token e rotazione |
| `PII_ENCRYPTION_KEYS`, `PII_ACTIVE_KEY_ID` | cifratura di nome e data di nascita |
| `LOGIN_*`, `ACCESS_TOKEN_TTL_S`, `REFRESH_TOKEN_TTL_S` | blocco, rate limit, durata dei token |
| `MONITOR_*` | soglie del "retraining consigliato" |
| `RETRAIN_LAUNCHER`, `RETRAIN_PYTHON` | avvio del job di retraining |

Senza una qualsiasi delle chiavi o password obbligatorie il servizio non parte (errore esplicito all'avvio).

## 4. Avvio e verifica

```powershell
.venv\Scripts\python.exe -m app
```

`python -m app` legge `HOST`, `PORT`, `WORKERS`, `FORWARDED_ALLOW_IPS` ed equivale a:

```powershell
.venv\Scripts\uvicorn.exe app.main:create_app --factory --host 127.0.0.1 --port 8000 --workers 2 --no-access-log --no-server-header --proxy-headers
```

(Gunicorn non funziona su Windows; in WP2 si potrà usare Gunicorn con worker Uvicorn.) Ogni worker è una replica
stateless: carica il modello all'avvio e non tiene stato tra le richieste.

Verifica:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/readyz
```

```powershell
Invoke-RestMethod http://127.0.0.1:8000/version
```

`/readyz` deve rispondere `ready` con `model`, `credentials_db`, `patients_db`, `log_db` a `ok`. Se il servizio
non parte, il motivo è nell'ultima riga di log con livello `ERROR` (modello non trovato o con hash diverso,
segreto mancante).

## 5. Flusso end-to-end con il simulatore

1. Con l'account admin, creare un medico: `POST /api/v1/admin/doctors` restituisce una password temporanea.
2. Il medico fa login e la cambia (`POST /api/v1/auth/change-password`).
3. Simulazione con i record dell'hold-out (password dalle variabili d'ambiente o chieste a terminale):

```powershell
.venv\Scripts\python.exe scripts\simulate_patients.py --doctor dr.rossi --admin admin --patients 10 --confirm
```

Il simulatore crea i pazienti, invia le 52 valutazioni dell'hold-out (mai il development set), conferma le
diagnosi con la colonna `class` e controlla che le metriche admin siano aumentate. Esce con codice 0 solo se tutto
il flusso è andato a buon fine. Con `--concurrency 8` invia richieste in parallelo e riporta latenza p50/p95 e
throughput.

## 6. Test

```powershell
.venv\Scripts\python.exe -m pytest
```

```powershell
.venv\Scripts\python.exe -m pytest --cov=app --cov-report=term-missing
```

I test usano solo i database `*_test` (schema ricreato a ogni esecuzione) e una copia temporanea del modello. I
test del retraining eseguono il job vero con `.venv-retrain` e vengono saltati se quell'ambiente manca.

## 7. Retraining, promozione e rollback del modello

**Retraining.** L'admin vede in `GET /api/v1/admin/model/status` lo stato `retraining_recommended` (o decide
comunque di riaddestrare) e chiama `POST /api/v1/admin/models/retrain`. Il job gira in un processo separato
(log in `models/jobs/<id>.log`); lo stato è in `GET /api/v1/admin/retrain-jobs/{id}`. In alternativa, a mano:

```powershell
.venv-retrain\Scripts\python.exe -m app.jobs.retrain --enqueue
```

Il risultato è una nuova versione in `models/vN/` registrata come `candidate` (non peggiore del modello attivo
sull'hold-out fisso) o `rejected`. `GET /api/v1/admin/models` mostra metriche e confronto.

**Approvazione.** `POST /api/v1/admin/models/vN/approve` (solo per i `candidate`; ricontrolla l'hash del file).

**Promozione** (il registro non cambia da solo il modello servito):

1. leggere `sha256` della versione in `GET /api/v1/admin/models`;
2. impostare in `.env` (o nell'ambiente) `MODEL_VERSION=vN` e `MODEL_SHA256=<sha256>`;
3. riavviare il servizio; verificare con `GET /version` e `GET /readyz`.

Con più repliche il riavvio va fatto una replica alla volta (in WP3 sarà il rolling update di Kubernetes); durante
il passaggio alcune richieste sono servite dalla versione precedente, e ogni predizione salva la versione che
l'ha prodotta.

**Rollback.** Stessa procedura con la versione precedente (`MODEL_VERSION` e `MODEL_SHA256` di prima, ancora
visibili in `GET /api/v1/admin/models`) e riavvio. I file delle versioni non vengono mai cancellati né
sovrascritti.

## 8. Rotazione delle chiavi

Dopo ogni modifica di `.env` riavviare il servizio (tutte le repliche).

**Firma dei JWT** (senza disconnettere nessuno):
1. spostare il segreto attuale in `JWT_PREVIOUS_SECRETS=k1:<vecchio segreto>`;
2. impostare un nuovo `JWT_SECRET` (≥ 32 byte casuali) e `JWT_KEY_ID=k2`; riavviare;
3. dopo almeno `ACCESS_TOKEN_TTL_S` (15 minuti) rimuovere `JWT_PREVIOUS_SECRETS` e riavviare.
I refresh token sono opachi e non dipendono da questa chiave. In caso di compromissione della chiave saltare il
punto 1: tutti gli access token emessi diventano subito invalidi.

**Cifratura dei dati identificativi:**
1. aggiungere la nuova chiave: `PII_ENCRYPTION_KEYS=p1:<vecchia>,p2:<nuova base64 di 32 byte>` e
   `PII_ACTIVE_KEY_ID=p2`; riavviare (i nuovi dati usano `p2`, i vecchi restano leggibili);
2. ricifrare i dati esistenti: `python scripts\reencrypt_pii.py` (conteggio per chiave), poi con `--apply`;
3. quando il conteggio di `p1` è 0, rimuovere `p1` da `PII_ENCRYPTION_KEYS` e riavviare.

**Password dei database:** togliere da `.env` la riga `*_PASSWORD` dell'utente da cambiare, rilanciare
`scripts\setup_db.py` (genera la nuova password e la applica con `ALTER ROLE`) e riavviare.

## 9. Manutenzione

- Pulizia dei dati di autenticazione scaduti (revoche, refresh token, tentativi di login oltre 30 giorni),
  pensata per un'esecuzione notturna: `python scripts\cleanup_tokens.py`.
- `log_db` è append-only: la sua crescita si gestisce con la conservazione/archiviazione a livello di database
  (fuori dall'ambito di questo lavoro).
- Specifica OpenAPI aggiornata: `python scripts\export_openapi.py` (scrive `docs/openapi.json`).
- Schema delle feature (solo se cambia il dataset): `python scripts\build_feature_schema.py`.

## 10. Problemi frequenti

| Sintomo | Causa probabile |
|---|---|
| `ModelLoadError: SHA-256 … does not match` all'avvio | `MODEL_SHA256` non corrisponde al file di `MODEL_VERSION` (file cambiato o variabile sbagliata) |
| `JWT_SECRET is not configured` / `PII_ENCRYPTION_KEYS … must be configured` | lanciare `scripts\generate_secrets.py` |
| `/readyz` 503 con `*_db: fail` | PostgreSQL fermo, password in `.env` non allineate (rilanciare `setup_db.py`) |
| login sempre 401 per un utente | account bloccato (attendere `LOGIN_LOCKOUT_S`), disattivato o password errata: per scelta l'errore è identico |
| 429 al login | rate limit per IP o username: attendere `Retry-After` |
| job di retraining `failed` | messaggio nel campo `error` del job e in `models/jobs/<id>.log`; spesso `RETRAIN_PYTHON` non impostato o modello attivo non verificabile |

## 11. Container (Docker Compose, WP2)

Comandi eseguiti dalla **radice del repository** (non da `backend/`), con Docker Desktop avviato. Le scelte sono in
[`DECISIONS.md`](DECISIONS.md) D21–D25.

| Servizio | Immagine | Avvio | Note |
|---|---|---|---|
| `db` | `postgres:17-alpine` | `up` | nessuna porta pubblicata, rete `data` interna |
| `api` | `secure-cloud/api` (`backend/Dockerfile`) | `up` | `/models` in sola lettura, `RETRAIN_LAUNCHER=none` |
| `frontend` | `secure-cloud/frontend` (`frontend/Dockerfile`) | `up` | unico ingresso: <http://127.0.0.1:8080> |
| `retrain` | `secure-cloud/retrain` (`backend/Dockerfile.retrain`) | `run` (profilo `jobs`) | esegue un job in coda e termina |
| `tools` | `secure-cloud/retrain` | `run` (profilo `tools`) | script di `backend/scripts/` |

### Primo avvio

Segreti locali (cartella `secrets/`, esclusa da git e dalle immagini): la password del superuser di Postgres,
generata a caso, e un `backend.env` vuoto che gli script riempiono. Va creato **prima** di qualsiasi comando
`docker compose`: se manca, Docker crea al suo posto una cartella.

```powershell
New-Item -ItemType Directory -Force secrets | Out-Null; $b = New-Object byte[] 32; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); [BitConverter]::ToString($b).Replace('-','').ToLower() | Set-Content -NoNewline -Encoding ascii secrets\pg_superuser.txt; New-Item -ItemType File secrets\backend.env | Out-Null
```

Build delle tre immagini per **linux/amd64 e linux/arm64** con `docker buildx bake` (definizione in
[`docker-bake.hcl`](../../docker-bake.hcl), stessi tag di `compose.yaml`). Richiede l'image store containerd di
Docker Desktop (*Settings → General → Use containerd for pulling and storing images*, attivo di default nelle
installazioni recenti): è quello che permette di caricare in locale un'immagine con più architetture. Su un PC
amd64 la parte arm64 è costruita con l'emulazione QEMU di Docker Desktop (qualche minuto in più).

```powershell
docker buildx bake --load
```

Verifica delle architetture contenute in un'immagine:

```powershell
docker buildx imagetools inspect secure-cloud/api:0.1.0
```

Solo l'architettura dell'host (più veloce durante lo sviluppo): `docker compose --profile jobs --profile tools build`.
Pubblicazione su un registry del manifest multi-architettura (Kubernetes su nodi arm64 o amd64 scarica la sua):

```powershell
$env:REGISTRY = "docker.io/<utente>/"; docker buildx bake --push
```

Database e bootstrap. `setup_db.py` chiede la password del superuser: è il contenuto di
`secrets\pg_superuser.txt`. Gli script scrivono password, chiavi e modello attivo in `secrets\backend.env`.

```powershell
docker compose up -d db
```

```powershell
docker compose run --rm tools scripts/setup_db.py --no-test
```

```powershell
docker compose run --rm tools scripts/generate_secrets.py
```

```powershell
docker compose run --rm tools scripts/migrate.py upgrade
```

```powershell
docker compose run --rm tools scripts/register_model.py --activate
```

```powershell
docker compose run --rm tools scripts/create_admin.py --username admin --display-name "Amministratore"
```

Avvio e verifica (`/readyz` deve rispondere `ready`):

```powershell
docker compose up -d
```

```powershell
docker compose ps
```

```powershell
Invoke-RestMethod http://127.0.0.1:8080/readyz
```

Log JSON di un servizio: `docker compose logs -f api`.

### Flusso end-to-end e carico

Come al §5, ma attraverso NGINX (dal venv dell'host):

```powershell
backend\.venv\Scripts\python.exe backend\scripts\simulate_patients.py --base-url http://127.0.0.1:8080 --doctor dr.rossi --admin admin --patients 10 --confirm --concurrency 8
```

Più repliche dell'API dietro lo stesso NGINX (il proxy le risolve a ogni richiesta):

```powershell
docker compose up -d --scale api=3
```

### Retraining, promozione e rollback

1. L'admin chiama `POST /api/v1/admin/models/retrain`: il job resta `queued` (launcher `none`).
2. Il job lo esegue il container `retrain`, che scrive la nuova versione nel volume `models`:

```powershell
docker compose run --rm retrain --job-id <id>
```

3. Approvazione come al §7. Promozione o rollback: `MODEL_VERSION` e `MODEL_SHA256` in `secrets\backend.env`, poi

```powershell
docker compose up -d --force-recreate api
```

### Analisi delle vulnerabilità (Docker Scout)

Richiede `docker login`. Lo script analizza le tre immagini locali e salva SBOM, CVE (markdown e SARIF),
raccomandazioni sull'immagine base e confronto tra tag in `reports\scout\<etichetta>\`:

```powershell
.\scripts\scout-scan.ps1 -Label before
```

Dopo le correzioni (immagine base o `requirements*.txt` aggiornati), nuova build con un altro tag e confronto:

```powershell
$env:TAG = "0.1.1"; docker buildx bake --load; .\scripts\scout-scan.ps1 -Label after -Tag 0.1.1 -CompareTo 0.1.0
```

Scout analizza l'architettura dell'host; per l'altra: `docker scout cves local://secure-cloud/api:0.1.0 --platform linux/arm64`.
In CI `.github/workflows/container-scan.yml` costruisce le tre immagini per amd64 e arm64 (6 job) e le scansiona
con Docker Scout: il job fallisce per CVE high/critical con una patch disponibile. Servono due secret nel repository
GitHub (Settings > Secrets and variables > Actions): `DOCKERHUB_USERNAME` e `DOCKERHUB_TOKEN`, un personal access
token di Docker Hub in sola lettura. Senza, il workflow si ferma al login.

### Arresto e pulizia

`docker compose down` ferma e rimuove i container; i volumi `pgdata` e `models` restano.
`docker compose down -v` cancella **anche** database e modelli, in modo irreversibile.

### Problemi frequenti (container)

| Sintomo | Causa probabile |
|---|---|
| `env file …secrets/backend.env not found` | cartella `secrets/` non creata (vedi Primo avvio) |
| `secrets/backend.env` è una cartella | un comando `docker compose run tools` è partito prima della creazione del file: cancellare la cartella e creare il file |
| `api` riavvia in loop, `MODEL_VERSION` mancante | bootstrap non completato (`register_model.py --activate`) |
| `api` unhealthy, `*_db: fail` | password in `secrets/backend.env` non allineate al database: rilanciare `setup_db.py` |
| `PermissionError` su `/app/backend/.env` (host Linux) | il file montato deve essere scrivibile dall'uid 10001 del container |
| build: `No matching distribution … (from --only-binary)` | un pacchetto non ha la wheel per Linux: togliere il flag e aggiungere `build-essential` solo allo stadio di build |

## 12. Kubernetes (WP3)

Avvio, operazioni, test di carico e limiti sono in [`k8s/README.md`](../../k8s/README.md).
