# Registro delle scelte fatte con il supporto dell'AI (backend)

Il report chiede di documentare, per ogni WP, gli argomenti trattati con gli strumenti di AI, il tipo di supporto
ricevuto e le decisioni prese. Questo registro riguarda il backend (WP1, parte applicativa), sviluppato con un
assistente di programmazione AI (Claude Code) a partire dal prompt `prompts/backend_agent_prompt.md`, per
milestone con verifica a ogni passo. I dettagli di ogni decisione sono in [`DECISIONS.md`](DECISIONS.md) (le voci
marcate *(AI)*).

**Tipo di supporto**: proposta del piano e dello schema dei dati (confermati dal team, con correzioni), scrittura
del codice e dei test, confronto di alternative, revisione dei risultati dei test, stesura della documentazione.
Le correzioni chieste dal team sono riportate in `PLAN.md` §5.

| Milestone | Argomento | Alternative considerate | Decisione |
|---|---|---|---|
| Piano | Flusso di migrazione del paziente | trasferimento diretto; accettazione del destinatario; approvazione admin | approvazione dell'admin, che vede solo pseudonimo e nomi (D1) |
| Piano | Hash della versione attiva | hash dentro `model.json` (richiede di modificare `model_training`); hash da configurazione | `MODEL_SHA256` da configurazione (D3) |
| Piano (correzione del team) | Output del retraining | copiare la pipeline; modificare `model_training`; reindirizzare in memoria `config` | reindirizzamento in memoria di tutti i percorsi di output verso `backend/models/<versione>/`, con test sugli hash (D4) |
| Piano (correzione del team) | Dataset del retraining | rifare bilanciamento e split; usare `dev_set` + casi confermati | `dev_set` + confermati esclusi quelli dell'hold-out, hold-out fisso (D5, D6) |
| a | Limite del body | middleware scritto a mano; middleware di Starlette | Starlette: FastAPI lo riconosce e restituisce 413 (il primo dava 400) (D13) |
| a | Log di accesso | log di Uvicorn; log applicativo | log JSON applicativo con il template della route; un test ha trovato URL completi nei log di `httpx` (D13) |
| b | Privilegi sulle tabelle | nello script di setup; nelle migrazioni | nelle migrazioni, versionati con lo schema; trigger append-only anche per l'owner (D14) |
| b | Riconoscimento dei rifiuti nei test | testo dell'errore; codice SQLSTATE | SQLSTATE: i messaggi del server locale sono in italiano (D14) |
| c | Revoca dei token | solo scadenza breve; controllo in DB a ogni richiesta | controllo in DB (account attivo, `jti`, cambio password): revoca immediata su tutte le repliche (D15) |
| c | Errori di login | messaggi specifici; messaggio unico | messaggio unico e tempo uniforme (hash fittizio), a costo di non dire all'utente che è bloccato (D15) |
| c | Risposte 422 | formato predefinito di FastAPI; formato ridotto | formato ridotto: il predefinito rimandava indietro password e valori clinici (D15) |
| c | Template della route con router annidati | `route.path`; ricostruzione dal percorso | ricostruzione: in questa versione di FastAPI `route.path` contiene solo l'ultima parte (D15) |
| d | Inferenza | rileggere il JSON a ogni richiesta (come `predict()`); array precalcolati | array precalcolati all'avvio, stesse operazioni di `model_training` per la parità a 1e-9 (D16) |
| d | Range plausibili | nessun controllo; min/max stretti del campione; margini larghi | margini di 10 volte l'intervallo osservato, limite inferiore 0 (D11, D16) |
| e | Cifratura dei dati identificativi | cifratura del DB; cifratura applicativa | AES-256-GCM applicativa con id della chiave e id del paziente come dato associato (D17) |
| e | Valutazione e migrazione concorrenti | nessun lock; lock sulla riga del paziente | lock sulla riga del paziente nella transazione della predizione (D17) |
| f | Errori di scrittura dell'audit | far fallire la richiesta; proseguire e registrare nel log applicativo | proseguire (SLA di disponibilità), evento completo nel log applicativo (D15, D18) |
| f | Revoca nello stesso secondo | `iat` intero; `iat` al millisecondo | millisecondo: un test ha mostrato token sopravvissuti a un reset nello stesso secondo (D18) |
| f | Transizioni del monitoraggio con più repliche | scritture libere; advisory lock | advisory lock di PostgreSQL: ogni transizione registrata una sola volta (D18) |
| g | Ambiente del job | stesso venv dell'API; venv dedicato | `.venv-retrain` con `requirements-retrain.txt`: l'API resta senza scikit-learn (D19) |
| g | Criterio di confronto | metriche salvate nei `model.json`; valutazione con l'inferenza del servizio | valutazione di candidato e attivo con lo stesso codice NumPy del servizio sull'hold-out fisso (D19) |
| h | Avvisi di configurazione | nessuno; blocco dell'avvio; avvisi | avvisi all'avvio in produzione (docs attivi, HSTS spento, DEBUG, job sull'host dell'API) |

### WP2 – Containerizzazione

| Argomento | Alternative considerate | Decisione |
|---|---|---|
| Numero di immagini | immagine unica API + retraining; un Dockerfile con due target; tre Dockerfile | tre immagini (api, retrain, frontend): l'immagine esposta e scalata resta senza scikit-learn (D21) |
| Avvio del job nei container | sottoprocesso dell'API; container separato | container `retrain` con `RETRAIN_LAUNCHER=none`, in WP3 Job Kubernetes (D22) |
| Model store | modello dentro l'immagine; volume condiviso | volume `models`, in sola lettura per l'API; l'integrità resta affidata a `MODEL_SHA256` (D22) |
| Server del frontend | `python dev_server.py`; NGINX unprivileged | NGINX: server di produzione, immagine piccola, stessa tecnologia dell'Ingress di WP3 (D24) |
| Scansione in CI | Docker Scout (richiede login Docker Hub); grype | Docker Scout sia in CI sia in locale, con secret Docker Hub nel repository; inizialmente in CI c'era grype (D25) |
| Supporto ARM64 | builder `docker-container` dedicato; cross-compilazione; builder predefinito con image store containerd | `docker buildx bake` per amd64 + arm64 con emulazione QEMU, Dockerfile invariati (D26) |

### WP3 – Kubernetes

| Argomento | Alternative considerate | Decisione |
|---|---|---|
| Cluster locale | Kubernetes di Docker Desktop; minikube; kind | kind: un control plane e due worker definiti in un file (D28) |
| Ingress | ingress-nginx; Gateway API; F5 NGINX Ingress Controller | F5 NGINX Ingress Controller, con RBAC ridotto: non legge i Secret dell'applicazione (D29) |
| Applicazione delle NetworkPolicy | CNI predefinito di kind; Calico; kube-router | kube-router: una prova ha mostrato che il CNI predefinito può ignorarle in silenzio (D30) |
| Avvio del retraining | API con permessi sul cluster; Job creato a mano; CronJob che legge la coda | CronJob con `--next` (D31) |
| Polling agent | CronJob; leader election di Kubernetes; lock su PostgreSQL | Deployment x2 con advisory lock e memoria dei campioni durante i guasti (D32) |
| Disponibilità del database | operatore con replica; istanza singola con backup | istanza singola con backup e ripristino provato (D33) |
| Errori 502 rari sotto carico | disattivare il keepalive; allungare il timeout di Uvicorn | timeout di Uvicorn maggiore di quello di NGINX (D34) |

**Cosa ha verificato il team**: il piano e lo schema dei database prima dell'implementazione, le correzioni su
retraining e privilegi (PLAN.md §5) e il risultato di ogni milestone (test eseguiti, cosa funziona, ipotesi).
