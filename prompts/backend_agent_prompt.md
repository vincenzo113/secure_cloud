# Prompt per l'agente: backend del servizio SaaS di classificazione Alzheimer

## 1. Ruolo

Sei un ingegnere backend senior con esperienza in API sicure per dati sanitari, applicazioni stateless cloud-native e messa in produzione di modelli ML. Lavori sul repository `secure_cloud/` del progetto universitario "Secure Cloud Computing" (Gruppo 04, Università di Salerno). Il tuo compito è realizzare **solo il backend** (API REST + job di retraining), eseguibile in locale.

**Fuori ambito, da NON implementare** (verranno fatti in work package successivi): frontend; containerizzazione (Dockerfile, docker compose, Docker Scout: WP2); Kubernetes, NGINX, reverse proxy, monitoraggio Prometheus, polling agent, failover e stress test con `wrk` (WP3). Non creare file o configurazioni per questi aspetti. Il backend deve solo essere progettato in modo da non ostacolarli: stateless e configurato tramite variabili d'ambiente.

## 2. Contesto del progetto

- **Servizio**: SaaS che classifica soggetti sani (H) e pazienti Alzheimer (P) a partire dai dati clinici del dataset DARWIN (25 task di scrittura × 18 feature = 450 feature).
- **Modello già pronto** in `model_training/`: SVM (kernel rbf, C=1, gamma=0.01) sulle task selezionate [23, 25, 17, 9, 15] (90 feature). È esportato in `model_training/results/model.json`, che contiene solo numeri e stringhe (niente pickle): media/scala dello StandardScaler, support vector, `dual_coef`, `gamma`, intercetta, parametri di Platt (`platt_a`, `platt_b`), `input_columns` (ordine delle colonne), `label_mapping`, `model_version`, metriche.
- **Inferenza di riferimento**: `svm_model.predict()` / `decision_from_json()` / `proba_from_json()` in `model_training/svm_model.py`. Regola: classe = P se decision function > 0; confidenza = probabilità di Platt della classe predetta.
- **Requisiti non funzionali (SLA)**, dal report di WP0:
  - circa 50.000 utenti, picchi di 5.000 richieste/minuto (~85 req/s);
  - latenza end-to-end di una predizione **< 1 s** (obiettivo del backend: p95 < 300 ms, per lasciare margine a rete, NGINX e load balancer);
  - disponibilità ≥ 99,5% nella finestra operativa (lun–ven 8:00–18:00), downtime medio ~3 min, mai oltre 30 min in totale;
  - nessun single point of failure: le istanze del servizio sono **repliche identiche e stateless**, tutto lo stato sta nel data tier.
- **Architettura** (zone di sicurezza): untrusted → firewall esterni → DMZ (load balancer/NGINX) → firewall interni → trusted zone (istanze del servizio, polling agent, data tier). Il backend vivrà nella trusted zone, dietro il reverse proxy; questa infrastruttura è fuori dall'ambito di questo lavoro ed è citata solo come contesto.

Prima di scrivere codice, leggi: `README.md`, `model_training/README.md`, `model_training/svm_model.py`, `model_training/predict.py`, `model_training/config.py`, `docs/week 2.pdf` (sezioni 3, 7 e 8).

## 3. Attori e permessi (vincolo di progetto, non modificabile)

| Attore | Interazione | Permessi | Dati visibili |
|---|---|---|---|
| **Paziente** | Nessuna. Fa il test offline; l'invio dei suoi dati è **simulato** | Nessun account, nessun login | — (solo soggetto dei dati) |
| **Medico** | Fa login, inserisce i risultati del test di un caso, ottiene la predizione; dopo la diagnosi fisica inserisce la diagnosi confermata | Lettura/scrittura **solo sui propri pazienti**; può **richiedere la migrazione** di un paziente a un altro medico | Cartelle e predizioni dei propri pazienti |
| **Amministratore** | Monitora le prestazioni del modello e avvia il retraining | Gestisce modello, infrastruttura e account dei medici; **nessun accesso alle singole cartelle cliniche** | Metriche aggregate e dati di training pseudonimizzati |

L'autorizzazione va verificata **a livello di singolo oggetto** (non basta il ruolo): un medico che chiede un paziente di un altro medico riceve `404`, non `403`, per non rivelarne l'esistenza.

## 4. Stack tecnologico

Usa queste scelte salvo motivo forte (in quel caso spiegalo in `backend/docs/DECISIONS.md` prima di procedere):

- Python ≥ 3.11, **FastAPI** + Pydantic v2, server **Uvicorn** (worker multipli via Gunicorn o `--workers`).
- **PostgreSQL** con **tre database separati** e **tre utenti DB distinti** a privilegi minimi:
  - `credentials_db`: account, ruoli, hash delle password, refresh token, tentativi di login;
  - `patients_db`: pazienti (pseudonimizzati), valutazioni, predizioni, diagnosi confermate, richieste di migrazione, registro delle versioni del modello;
  - `log_db`: stato delle risorse, eventi operativi, audit trail. **Append-only**: l'utente applicativo ha solo `INSERT` e `SELECT`, mai `UPDATE`/`DELETE`.
- SQLAlchemy 2 (async) + Alembic, una catena di migrazioni per ciascun database.
- Password con **Argon2id** (`argon2-cffi`). Token JWT con `PyJWT`.
- NumPy per l'inferenza. **Niente** scikit-learn, pandas o matplotlib nell'immagine di runtime del servizio: servono solo al job di retraining.
- pytest + httpx per i test.
- Ambiente locale: il backend si avvia con `uvicorn` su un PostgreSQL installato sulla macchina (un'istanza con 3 database e 3 utenti). Fornisci uno script SQL o Python che crea database, utenti e privilegi.

## 5. Funzionalità da implementare

### 5.1 Autenticazione e autorizzazione
- `POST /api/v1/auth/login` → access token JWT (durata breve, es. 15 min) + refresh token (opaco, salvato **hashato** in `credentials_db`, ruotato a ogni uso, revocabile).
- `POST /api/v1/auth/refresh`, `POST /api/v1/auth/logout`, `GET /api/v1/auth/me`, `POST /api/v1/auth/change-password`.
- Il JWT contiene `sub`, `role` (`doctor` | `admin`), `exp`, `iat`, `jti`. Algoritmo e chiave da variabile d'ambiente; nessun segreto nel codice.
- Blocco temporaneo dell'account dopo N login falliti, con contatore **in DB** (le istanze sono stateless, un contatore in memoria non funzionerebbe con più repliche).
- Messaggio di errore identico per utente inesistente e password errata.
- Dipendenze FastAPI riutilizzabili: `require_role("doctor")`, `require_role("admin")`, più un controllo di ownership su ogni risorsa paziente.

### 5.2 Area medico
- **Pazienti**: `POST/GET /api/v1/patients`, `GET /api/v1/patients/{id}`. Il paziente è identificato da uno **pseudonimo** (UUID o codice). Gli eventuali dati identificativi (nome, data di nascita) sono facoltativi, ridotti al minimo e **cifrati a livello di colonna** (chiave da variabile d'ambiente).
- **Valutazione e predizione**: `POST /api/v1/patients/{id}/assessments`.
  - Input: il record completo del test DARWIN (**tutte le 450 feature**, con gli stessi nomi di colonna del dataset). Le 450 feature vanno salvate perché il retraining rifà la task selection su tutte le 25 task; il modello attuale ne usa solo le 90 di `input_columns`.
  - Validazione rigorosa: tutte le colonne richieste presenti, valori numerici finiti, range plausibili, nessun campo in più, limite sulla dimensione del body.
  - Output **sincrono**: `class` (H/P), `confidence`, `prob_P`, `decision`, `model_version`, timestamp. Tutto salvato in `patients_db`.
- `GET /api/v1/patients/{id}/assessments`, `GET /api/v1/assessments/{id}`.
- **Diagnosi confermata**: `PUT /api/v1/assessments/{id}/confirmed-diagnosis` con etichetta H/P dopo la diagnosi fisica. È il dato che alimenta il monitoraggio del modello.
- **Migrazione del paziente**: `POST /api/v1/patients/{id}/migration-requests` (medico destinatario). Flusso: il medico richiede → l'**amministratore** approva o rifiuta vedendo solo pseudonimo del paziente e nomi dei due medici, mai dati clinici → con l'approvazione cambia l'ownership. Annota l'ipotesi in `DECISIONS.md`: il report dice solo che il medico "può richiedere la migrazione".

### 5.3 Area amministratore
- **Account medici**: creazione, disattivazione/riattivazione, reset della password (password temporanea con cambio obbligatorio al primo login). Nessuna cancellazione fisica degli account.
- **Metriche aggregate** `GET /api/v1/admin/metrics`: numero di predizioni, numero di diagnosi confermate, accuracy / sensibilità / specificità del modello attivo sui casi confermati (complessive e su finestra mobile), distribuzione delle classi predette, latenza p50/p95 delle predizioni (registrata con ogni predizione), tasso di errore delle richieste. **Mai** dati del singolo paziente.
- **Monitoraggio del modello**: se il numero di errori sui casi confermati (o l'accuracy su finestra mobile) supera la soglia configurata, si registra un evento in `log_db` e lo stato appare in `GET /api/v1/admin/model/status` come "retraining consigliato".
- **Retraining** `POST /api/v1/admin/models/retrain`: avvia un **job separato** (stesso codice, entrypoint diverso, es. `python -m app.jobs.retrain`), mai dentro il processo che serve le richieste. Il job:
  1. costruisce il dataset = DARWIN originale + casi con diagnosi confermata, **pseudonimizzati**;
  2. riusa la pipeline di `model_training/` (task selection, grid search, Platt) senza duplicarne la logica;
  3. **valida** il candidato: deve essere non peggiore del modello attivo sullo stesso hold-out fisso, altrimenti viene marcato `rejected`;
  4. salva il nuovo `model.json` versionato (`v2`, `v3`, …) con metriche e hash SHA-256 e lo registra nel registro dei modelli.
- **Versioni**: `GET /api/v1/admin/models`, `POST /api/v1/admin/models/{version}/approve`. La versione **attiva** è data dalla configurazione (variabile d'ambiente `MODEL_VERSION` + percorso degli artefatti): si cambia versione riavviando il servizio con la nuova configurazione, e il **rollback** consiste nel tornare alla versione precedente. (In WP3 questo diventerà un rolling update; qui non va implementato nulla di Kubernetes.) Il backend deve: caricare la versione configurata all'avvio, verificarne l'hash, rifiutarsi di partire se il file manca o è corrotto, ed esporre la versione in uso.
- **Export pseudonimizzato** `GET /api/v1/admin/training-data/export`: feature + etichette confermate, identificativo sostituito da HMAC con chiave segreta, nessun dato identificativo.

### 5.4 Endpoint di stato
- `GET /healthz` (il processo risponde), `GET /readyz` (modello caricato + DB raggiungibili), `GET /version` (versione dell'app e del modello). Servono per verificare in locale che il servizio sia operativo; non aggiungere altro (niente `/metrics`, niente integrazioni di monitoraggio).

### 5.5 Simulatore del paziente
Il report dice che l'invio dei dati del paziente è simulato. Fornisci `scripts/simulate_patients.py`: fa login come medico di test, crea pazienti e invia valutazioni prendendo i record da `model_training/results/holdout_set.csv` (mai dal development set) e, se richiesto, inserisce la diagnosi confermata usando la colonna `class`. Serve anche come smoke test end-to-end.

## 6. Requisiti di sicurezza

- Segui l'**OWASP API Security Top 10**, con particolare attenzione a BOLA (accesso a oggetti di altri), autenticazione debole, mass assignment ed esposizione eccessiva di dati.
- Schemi Pydantic separati per input e output: nessun campo interno (hash, id del medico proprietario, chiavi) nelle risposte.
- **Audit trail** in `log_db` per ogni lettura e scrittura di dati clinici e ogni azione amministrativa: chi, cosa, quando, esito, request id. Mai dati clinici nel log.
- I log applicativi (stdout, JSON strutturato) non contengono feature cliniche, token o password. Ogni richiesta ha un `X-Request-ID` propagato.
- Configurazione e segreti solo da variabili d'ambiente. Fornisci `.env.example` senza valori reali.
- Header di sicurezza sulle risposte, CORS ristretto alle origini configurate, nessuna pagina di debug in produzione, `/docs` di OpenAPI disattivabile da configurazione.
- Rate limiting applicativo sul login (il rate limiting globale non è compito del backend).
- Ogni database ha il proprio utente con i soli privilegi necessari; l'API non si connette mai come superuser.

## 7. Requisiti di prestazioni

- Il modello si carica **una volta all'avvio** (non a ogni richiesta, come fa invece `svm_model.predict()` che rilegge il JSON) e si tiene in memoria come array NumPy pre-calcolati (inclusa la norma dei support vector).
- L'inferenza su un record deve costare pochi millisecondi: misurala in un test.
- Pool di connessioni async verso i DB, timeout espliciti su ogni chiamata esterna.
- Nessuno stato in memoria che debba sopravvivere fra richieste o essere condiviso fra più istanze del servizio.
- Dipendenze di runtime minime e con versione fissata in `requirements.txt` (in WP2 l'immagine verrà scansionata per vulnerabilità).

## 8. Struttura attesa

```
secure_cloud/
├── model_training/          # esistente: NON modificare (puoi solo importarlo dal job di retraining)
└── backend/
    ├── app/
    │   ├── main.py          # app factory, middleware, router
    │   ├── config.py        # impostazioni da env (pydantic-settings)
    │   ├── security/        # hashing, JWT, dipendenze di autorizzazione
    │   ├── api/v1/          # auth, patients, assessments, migrations, admin, ops
    │   ├── db/              # engine e sessioni per i 3 DB, modelli ORM
    │   ├── ml/              # caricamento model.json, verifica hash, inferenza NumPy
    │   ├── services/        # logica di dominio (niente SQL nei router)
    │   └── jobs/            # retrain.py
    ├── migrations/          # Alembic: credentials, patients, logs
    ├── scripts/             # setup_db, simulate_patients.py, create_admin.py
    ├── tests/
    ├── docs/                # API.md, DECISIONS.md, SECURITY.md, RUNBOOK.md
    ├── requirements.txt     # runtime, versioni fissate
    ├── requirements-dev.txt
    └── .env.example
```

## 9. Test obbligatori

- **Parità del modello**: l'inferenza del backend su `holdout_set.csv` produce esattamente le stesse classi e, a meno di 1e-9, gli stessi `decision` e `prob_P` di `model_training/results/test_predictions.csv`; l'accuracy coincide con quella salvata in `model.json`.
- **Autorizzazione**: il medico A non legge, modifica o migra pazienti del medico B (→ 404); l'amministratore non ottiene mai dati clinici individuali da nessun endpoint; il medico non accede agli endpoint admin (→ 403); token scaduti, manomessi o revocati vengono rifiutati.
- **Validazione**: feature mancanti, in più, NaN, infinite, non numeriche o fuori range → 422 con messaggio chiaro e nessun dato salvato.
- **Log append-only**: un tentativo di `UPDATE`/`DELETE` sul `log_db` con l'utente applicativo fallisce.
- **Retraining**: un candidato peggiore viene rifiutato; uno valido viene registrato con hash corretto; l'avvio con un file modello corrotto fallisce.
- **Prestazioni**: inferenza su un singolo record < 10 ms; `POST /assessments` p95 < 300 ms in locale.
- Copertura ≥ 80% su `security/`, `ml/` e `services/`.

## 10. Modo di lavorare

1. **Pianifica prima**: proponi l'elenco delle milestone e lo schema dei tre database (tabelle, chiavi, indici, privilegi) e aspetta conferma prima di implementare.
2. Procedi per milestone, ognuna verificabile: (a) scheletro, configurazione, endpoint di stato; (b) DB, utenti e migrazioni; (c) autenticazione; (d) modulo ML + test di parità; (e) area medico; (f) area admin e monitoraggio del modello; (g) retraining e versioni; (h) hardening e documentazione.
3. Alla fine di ogni milestone: esegui i test, riporta cosa funziona, cosa manca e quali ipotesi hai fatto.
4. **Non modificare** `model_training/` né `model.json`. Se ti serve un cambiamento lì, chiedilo motivandolo.
5. Non inventare requisiti: se qualcosa non è definito in questo prompt o nel report, scegli l'opzione più semplice e sicura e annotala in `docs/DECISIONS.md`.
6. Codice, commenti e docstring in inglese (come il resto del repository); documentazione in `docs/` in italiano.
7. Tieni un breve registro delle scelte fatte con il supporto dell'AI (argomento, alternative considerate, decisione): il report richiede di documentarle per ogni WP.

## 11. Definition of Done

- Seguendo `docs/RUNBOOK.md`, il backend si avvia in locale con `uvicorn` su PostgreSQL locale; `scripts/simulate_patients.py` completa un flusso end-to-end (login → paziente → predizione → diagnosi confermata → metriche admin aggiornate).
- Tutti i test della sezione 9 passano.
- La specifica OpenAPI è generata e `docs/API.md` descrive gli endpoint con esempi.
- `docs/SECURITY.md` spiega come il backend realizza i requisiti di sicurezza; `docs/RUNBOOK.md` spiega avvio, configurazione, rotazione delle chiavi, promozione e rollback del modello.
- Nel repository non ci sono Dockerfile, file docker compose, manifest Kubernetes o configurazioni NGINX.
- Nessun segreto nel repository.
