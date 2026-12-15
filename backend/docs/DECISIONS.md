# Decisioni di progetto del backend

Registro delle scelte non definite dal prompt o dal report (WP0), con la motivazione. Per ogni voce: contesto,
alternative considerate, decisione. Le voci marcate *(AI)* sono state discusse con il supporto dell'assistente AI,
come richiesto dal report per ogni WP.

## D1. Migrazione del paziente *(AI)*
- **Contesto**: il report dice solo che il medico "può richiedere la migrazione di un paziente".
- **Alternative**: (a) il medico trasferisce direttamente; (b) il medico destinatario accetta; (c) approvazione
  dell'amministratore.
- **Decisione**: (c). Il medico proprietario crea la richiesta indicando il medico destinatario; l'amministratore
  approva o rifiuta vedendo solo lo pseudonimo del paziente e i nomi dei due medici, mai dati clinici; con
  l'approvazione cambia `owner_doctor_id`. Una sola richiesta `pending` per paziente; il richiedente può annullarla.

## D2. Pseudonimo del paziente *(AI)*
- **Decisione**: l'UUID v4 casuale generato dal backend è lo pseudonimo esposto dall'API. Nome e data di nascita
  sono facoltativi e salvati cifrati (AES-256-GCM, chiave da variabile d'ambiente con id per la rotazione).

## D3. Versione attiva del modello e hash *(AI)*
- **Contesto**: `model.json` non contiene un hash e `model_training/` non va modificato.
- **Decisione**: la versione attiva è data da `MODEL_VERSION` + `MODEL_SHA256` (hash atteso, da configurazione).
  Gli artefatti stanno in `backend/models/<versione>/model.json`; la v1 è una copia di
  `model_training/results/model.json`. All'avvio il servizio rifiuta di partire se il file manca, l'hash non
  coincide, il JSON non è valido o il suo `model_version` è diverso da `MODEL_VERSION`.

## D4. Il retraining non scrive in `model_training/results/` *(AI)*
- **Contesto**: il job deve riusare la pipeline di `model_training/` senza duplicarne la logica, ma quei moduli
  scrivono nei percorsi di `config` (risultati, figure, log, CSV di split, `model.json`).
- **Alternative**: (a) copiare la pipeline nel backend (duplicazione, vietata); (b) modificare `model_training/`
  per accettare una cartella di output (vietato senza richiesta); (c) reindirizzare in memoria gli attributi di
  `config` nel processo del job.
- **Decisione**: (c). Il job legge prima `dev_set.csv` e `holdout_set.csv` dai percorsi originali, poi imposta
  `config.MODEL_VERSION` e reindirizza `RESULTS_DIR`, `FIGURES_DIR`, `MODEL_PATH`, `LOG_PATH`, `DEV_PATH`,
  `HOLDOUT_PATH`, `DROPPED_PATH` verso `backend/models/<versione>/`. I parametri di default legati al momento
  dell'import (es. `export_model(path=config.MODEL_PATH)`) vengono passati esplicitamente. Un test verifica che gli
  hash SHA-256 di tutti i file di `model_training/results/` siano identici prima e dopo un retraining.

## D5. Dataset e confronto del retraining
- **Decisione**: niente undersampling né nuovo split. Training = `dev_set.csv` così com'è + casi con diagnosi
  confermata (pseudonimizzati: nessun identificativo entra nel dataset), esclusi quelli il cui vettore di feature
  coincide con un record di `holdout_set.csv`. Il candidato si confronta con il modello attivo sempre su
  `holdout_set.csv` così com'è (hold-out fisso): è `rejected` se ha accuracy minore, o accuracy uguale e ROC-AUC
  minore.
- **Motivo dell'esclusione**: un caso dell'hold-out nel training renderebbe il confronto ottimistico.

## D6. Effetto del simulatore sul retraining della demo
- `scripts/simulate_patients.py` invia per specifica i record di `holdout_set.csv` e usa la colonna `class` come
  diagnosi confermata. Per D5 tutti questi casi vengono esclusi dal training, quindi nella demo il retraining
  addestra di fatto sul solo `dev_set.csv` e produce un modello **praticamente uguale a v1** (stesse task, stessi
  iperparametri; possono cambiare solo dettagli numerici trascurabili). La demo dimostra quindi il flusso
  (job separato, validazione, registro, hash, approvazione, rollback), non un miglioramento del modello: per
  quello servirebbero nuovi soggetti reali, esterni al dataset DARWIN.

## D7. File di WP2 già presenti
- `Dockerfile` (segnaposto) e `.github/workflows/container-scan.yml` alla radice esistevano già e restano come
  sono. Il vincolo di questo lavoro è non crearne di nuovi: nessun Dockerfile, compose, manifest Kubernetes o
  configurazione NGINX viene aggiunto.
- **Aggiornamento (WP2)**: il vincolo valeva solo per WP1 ed è decaduto con l'inizio della containerizzazione. Il
  `Dockerfile` segnaposto alla radice (`FROM scratch`) è stato eliminato; `container-scan.yml` ora costruisce e
  scansiona le tre immagini di D21.

## D8. Revoca degli access token
- **Decisione**: lista `revoked_access_tokens` in `credentials_db` con indice su `jti` (chiave primaria) e su
  `expires_at`. A ogni logout l'API cancella un lotto limitato di righe scadute; `scripts/cleanup_tokens.py` fa la
  pulizia completa (anche di refresh token e tentativi di login vecchi) ed è pensato per essere schedulato.
  Ogni richiesta autenticata controlla anche che l'account sia attivo e che il token sia stato emesso dopo
  l'ultimo cambio di password: una query (~1 ms) che rende la revoca immediata su tutte le repliche.

## D9. Utente DB del job di retraining
- **Decisione**: quarto utente `retrain_job`. Scrive **solo** in `retrain_jobs` e `model_versions`; legge solo le
  colonne `id, features, feature_schema_version, confirmed_class` di `assessments`. Non vede `patients` né le PII.
  Gli eventi operativi del job vanno in `log_db` tramite l'utente `log_app` (solo `INSERT`/`SELECT`).

## D10. Avvio del job di retraining
- **Decisione**: `POST /api/v1/admin/models/retrain` inserisce un job `queued` e, con `RETRAIN_LAUNCHER=subprocess`
  (default in locale), lancia `python -m app.jobs.retrain --job-id …` come processo separato. Con
  `RETRAIN_LAUNCHER=none` il job resta in coda e si esegue a mano (o, in WP3, come Job Kubernetes). Il job prende
  la riga con `SELECT … FOR UPDATE SKIP LOCKED`, quindi due lanci non eseguono lo stesso job.

## D11. Range plausibili delle feature
- **Decisione**: generati una volta da `dataset/data.csv` in `app/ml/feature_schema.json` insieme all'ordine
  canonico delle 450 colonne. Limite inferiore 0 per le colonne sempre ≥ 0 nel dataset, altrimenti
  `min − 10·(max−min)`; limite superiore `max + 10·(max−min)`. Larghi apposta: devono scartare valori assurdi
  (errori di unità, overflow), non soggetti reali fuori dal campione di 174 persone.

## D13. Superficie HTTP (milestone a) *(AI)*
- **Limite del body**: `RequestBodyLimitMiddleware` di Starlette invece di un middleware scritto a mano. FastAPI lo
  riconosce e risponde 413 anche quando il body arriva a pezzi (chunked); un middleware proprio veniva invece
  trasformato da FastAPI in un generico 400.
- **Request id**: un `X-Request-ID` in ingresso viene propagato solo se ben formato (8–64 caratteri
  `[A-Za-z0-9._-]`), altrimenti se ne genera uno nuovo: evita che un client inietti testo arbitrario nei log.
- **Log di accesso**: scritto dall'applicazione con il template della route (`/api/v1/patients/{patient_id}`),
  mai con l'URL reale o la query string. Il log di accesso di Uvicorn è disattivato e i logger di `httpx`/`httpcore`
  sono limitati a WARNING, perché a livello INFO scrivono URL completi (trovato da un test).
- **Errori 500**: risposta JSON generica con il solo request id, niente stack trace; header di sicurezza presenti
  anche sulle risposte di errore.
- **Header**: `nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store` (le
  risposte contengono dati clinici), CSP `default-src 'none'` (più permissiva solo su `/docs` e `/redoc`, quando
  abilitate), HSTS attivabile da configurazione. L'header `server` di Uvicorn è disattivato.
- **Default sicuri**: senza configurazione `APP_ENV=production`, `/docs` disattivate, nessuna origine CORS; `*`
  come origine CORS viene rifiutato all'avvio.
- **`/readyz`**: esegue in parallelo i controlli registrati (modello, database: aggiunti nelle milestone b e d)
  con timeout di 2 s; restituisce solo `ok`/`fail` per componente, il motivo va nel log.

## D14. Database, utenti e migrazioni (milestone b) *(AI)*
- **Chi fa cosa**: `scripts/setup_db.py` (una volta, con il superuser) crea i cinque utenti, i tre database più i
  `*_test`, revoca `CONNECT` e lo schema `public` a `PUBLIC` e concede `CONNECT` solo agli utenti previsti. I
  privilegi sulle singole tabelle e il trigger append-only stanno **nelle migrazioni**, così sono versionati
  insieme allo schema. La password del superuser non viene salvata; quelle dei cinque utenti sono generate a caso
  e scritte solo in `backend/.env`.
- **Migrazioni**: revisioni iniziali generate con l'autogenerate di Alembic da un database vuoto e riviste a mano
  (aggiunti GRANT e trigger). Un test confronta lo schema migrato con i modelli ORM, per scoprire divergenze.
- **Un solo retraining alla volta**: indice unico parziale su `retrain_jobs` per gli stati `queued`/`running`.
- **Timeout**: connessione 3 s, attesa di una connessione libera nel pool 3 s, `statement_timeout` 5 s e
  `idle_in_transaction_session_timeout` 10 s impostati per ogni connessione.
- **Isolamento**: ogni utente applicativo può connettersi solo al proprio database (verificato dai test), e non
  può creare tabelle. `cred_app` ha `DELETE` solo su `revoked_access_tokens` e `login_attempts` (pulizia delle
  righe scadute); la pulizia dei `refresh_tokens` scaduti la fa `scripts/cleanup_tokens.py` con l'utente owner.
- **Limite noto**: l'owner `sc_migrator` potrebbe rimuovere il trigger append-only (è il proprietario delle
  tabelle). Per questo è usato solo da migrazioni e manutenzione, e le sue credenziali non sono date all'API.
- **Test**: i messaggi del server PostgreSQL locale sono localizzati (italiano), quindi i test riconoscono i
  rifiuti dal codice SQLSTATE `42501`, non dal testo.

## D15. Autenticazione (milestone c) *(AI)*
- **Access token**: JWT HMAC (HS256 di default, solo HS256/384/512 accettati: `none` e algoritmi asimmetrici
  rifiutati), 15 minuti, claim `sub, role, iat, exp, jti` più `iss`/`aud`. Il `kid` nell'header permette la
  rotazione: `JWT_PREVIOUS_SECRETS` sono accettati solo in verifica.
- **Controllo in DB a ogni richiesta** (una query su `credentials_db`): account attivo, ruolo uguale a quello del
  token, `jti` non revocato, token emesso dopo l'ultimo cambio password. Così logout, disattivazione e cambio
  password valgono subito su tutte le repliche. Il ruolo usato per l'autorizzazione è quello del DB.
- **Refresh token**: opaco (256 bit), salvato solo come SHA-256, durata 12 ore (una giornata lavorativa), ruotato a
  ogni uso con `SELECT … FOR UPDATE`. Il riuso di un token già ruotato (furto/replay) revoca l'intera famiglia,
  cioè tutte le sessioni nate dallo stesso login.
- **Errori indistinguibili**: utente inesistente, password errata, account bloccato o disattivato → stesso 401
  `Invalid credentials`; per l'utente inesistente si verifica comunque un hash fittizio, così il tempo di risposta
  non rivela se l'account esiste. Conseguenza: un utente bloccato non sa di esserlo (riceve lo stesso errore).
- **Blocco**: 5 fallimenti consecutivi → 15 minuti; incremento atomico in DB (vale anche tra repliche, verificato
  da un test con due istanze). Al blocco il contatore riparte da zero.
- **Rate limiting del login**: finestra scorrevole di 60 s su `login_attempts`, 10 tentativi per IP e 10 per
  username, risposta 429 con `Retry-After`. Il limite per username permette a un attaccante di bloccare
  temporaneamente il login di un utente: è il compromesso accettato per fermare il brute force distribuito.
- **Argon2id**: parametri RFC 9106 (t=3, 64 MiB, p=4), eseguito in un thread separato per non bloccare l'event
  loop; rehash automatico al login se i parametri cambiano. I test usano parametri ridotti.
- **Password temporanea**: `must_change_password` limita l'account a `/auth/me`, `/auth/change-password` e
  `/auth/logout` (403 altrove). Il cambio password chiude tutte le altre sessioni e restituisce una nuova coppia
  di token. Una password errata nel cambio conta come login fallito (un token rubato non permette di indovinare la
  password).
- **Politica password**: 12–128 caratteri, non contiene lo username, almeno 5 caratteri distinti.
- **Audit**: login (riuscito, negato con motivo, rate limited), refresh, logout e cambio password vanno in
  `audit_events`, senza password né token. Se `log_db` non è raggiungibile la richiesta non fallisce: l'evento
  completo finisce nel log applicativo con il messaggio `audit write failed` (scelta a favore della
  disponibilità richiesta dallo SLA).
- **Errori 422**: il gestore di FastAPI rimanda indietro i valori ricevuti (`input`); è stato sostituito da uno che
  restituisce solo posizione e messaggio, così password e feature cliniche non tornano mai nella risposta.
- **Log di accesso**: con i router annidati questa versione di FastAPI espone in `route.path` solo l'ultima parte
  del percorso; il middleware ricostruisce il template completo (`/api/v1/auth/login`). Trovato con il primo test
  di autenticazione.

## D16. Modulo ML (milestone d) *(AI)*
- **Caricamento**: una sola volta per processo, all'avvio (lifespan), prima di accettare richieste. L'artefatto
  viene letto come byte, se ne calcola lo SHA-256 e solo se coincide con `MODEL_SHA256` viene interpretato. Il
  servizio non parte se il file manca, l'hash è diverso, il JSON non è valido, la struttura è incoerente (forme di
  scaler, support vector e `dual_coef`, valori non finiti, kernel non supportato) o `model_version` è diverso da
  `MODEL_VERSION`.
- **Inferenza**: stesse operazioni di `decision_from_json` / `proba_from_json` di `model_training`, nello stesso
  ordine (per la parità a 1e-9), con le parti costanti precalcolate: array dello scaler, support vector e loro
  norme al quadrato, `dual_coef`. Classe P se la decision function è > 0 (come `svm_model.predict`); confidenza =
  probabilità di Platt della classe predetta. Tempo misurato: circa 0,01 ms per record, molto sotto i 10 ms.
- **Input**: il modello riceve sempre il vettore completo delle 450 feature nell'ordine canonico e seleziona le
  proprie 90 colonne tramite indici calcolati all'avvio (`input_columns` del `model.json`). Un modello futuro con
  task diverse funziona senza cambiare il codice.
- **Store dei modelli**: `backend/models/<versione>/model.json`, escluso dal versionamento (gli artefatti sono
  copiati da `register_model.py` o prodotti dal job di retraining). `register_model.py` valida l'artefatto con lo
  stesso loader del servizio, non sovrascrive mai un file esistente diverso, lo registra in `model_versions` e con
  `--activate` scrive `MODEL_VERSION` e `MODEL_SHA256` in `.env`. La v1 è registrata con stato `approved`.
- **Schema delle feature**: `app/ml/feature_schema.json`, generato da `scripts/build_feature_schema.py`, contiene
  ordine delle colonne, min/max osservati, limiti accettati e SHA-256 del CSV di origine. Nel dataset tutte le 450
  colonne sono non negative, quindi il limite inferiore è sempre 0. Un test verifica che il file corrisponda al
  dataset.
- **Validazione**: rifiutati colonne mancanti o in più, valori non numerici (anche stringhe numeriche e booleani,
  che Python considera interi), `NaN`/`Infinity` (il parser JSON di Python li accetta come letterali), valori fuori
  range. Tutti i problemi sono riportati insieme, con i nomi delle colonne ma mai i valori.
- **Test**: usano una copia temporanea di `model_training/results/model.json`, mai lo store reale.

## D17. Area medico (milestone e) *(AI)*
- **Ownership (BOLA)**: ogni query sui dati clinici è filtrata per `owner_doctor_id` = medico autenticato, anche
  quelle sulle valutazioni (join con il paziente). Un oggetto di un altro medico produce la stessa risposta di uno
  inesistente (404 con lo stesso corpo, verificato da un test su tutti gli endpoint). Gli endpoint clinici sono
  `require_role("doctor")`: l'amministratore riceve 403 e non vede mai dati individuali.
- **Pseudonimo**: l'UUID del paziente. Nome e data di nascita sono facoltativi e cifrati con AES-256-GCM; il
  formato salvato contiene l'id della chiave (rotazione) e usa l'id del paziente come dato associato, quindi un
  dato cifrato copiato su un altro paziente non si decifra. Le chiavi stanno solo nelle variabili d'ambiente.
- **Valutazione**: validazione delle 450 feature nello schema di input (422 prima di toccare il DB, quindi nulla
  viene salvato); predizione sincrona nella stessa transazione dell'inserimento, con lock sulla riga del
  paziente (una migrazione approvata nello stesso istante non può separare valutazione e proprietario). Con la
  predizione si salvano `inference_ms` e `latency_ms` (dall'ingresso della richiesta al salvataggio), usate dalle
  metriche admin.
- **Output**: `class`, `confidence`, `prob_P`, `decision`, `model_version`, `created_at` come da prompt; l'elenco
  delle valutazioni non contiene le feature, il dettaglio `GET /assessments/{id}` sì (il medico vede la cartella
  del proprio paziente).
- **Mass assignment**: tutti gli schemi di input rifiutano campi sconosciuti; proprietario, predizione, autore e
  date non sono mai impostabili dal client.
- **Diagnosi confermata**: `PUT` idempotente; inviarla di nuovo la corregge (l'audit registra `corrected`). Dopo
  la conferma vengono chiamati gli hook di monitoraggio del modello (area admin); un loro errore non annulla la
  conferma.
- **Migrazioni, lato medico**: `GET /doctors` elenca gli altri medici attivi (solo id e nome) per scegliere il
  destinatario; destinatario non valido (sé stesso, admin, disattivato, inesistente) → 422; una sola richiesta
  pendente per paziente (409); il richiedente può annullarla finché è pendente.
- **Audit**: ogni lettura e scrittura clinica, anche negata (`not_found`), con attore, risorsa (pseudonimo) e
  request id; nei dettagli mai nomi o valori clinici (verificato da un test).
- **Prestazioni misurate** (test, PostgreSQL locale): `POST /assessments` mediana 5,3 ms, p95 5,8 ms (obiettivo
  p95 < 300 ms).

## D18. Area amministratore (milestone f) *(AI)*
- **Account**: l'API gestisce solo account medico (gli admin si creano con `scripts/create_admin.py`); un id di
  admin sugli endpoint `/admin/doctors/...` dà 404. Creazione e reset generano una password temporanea casuale
  (~120 bit) restituita una sola volta, con cambio obbligatorio al primo login. Disattivazione e reset chiudono
  tutte le sessioni dell'account. Nessuna cancellazione fisica.
- **Revoca nello stesso secondo**: un test ha mostrato che un token emesso nello stesso secondo di un reset
  restava valido (`iat` intero). Ora `iat` ha precisione al millisecondo (RFC 7519 ammette NumericDate non
  intere) ed è confrontato con l'istante del cambio password.
- **Migrazioni, lato admin**: elenco con solo pseudonimo e nomi dei due medici. L'approvazione è atomica: richiesta
  bloccata `FOR UPDATE`, cambio di proprietario solo se il paziente appartiene ancora al medico richiedente
  (altrimenti 409) e il destinatario è ancora un medico attivo (altrimenti 422).
- **Metriche** (`GET /admin/metrics?hours=`): totali di predizioni e diagnosi confermate, predizioni per versione,
  distribuzione delle classi predette, prestazioni del modello attivo (accuracy, sensibilità = recall di P,
  specificità = recall di H, matrice di confusione) complessive e sulla finestra mobile, latenza p50/p95 delle
  richieste di predizione e dell'inferenza (dai valori salvati con ogni predizione), tasso di errori 4xx/5xx delle
  richieste `/api/*` nel periodo. Solo aggregati.
- **Metriche delle richieste**: una riga in `log_db.request_metrics` per richiesta API, scritta dopo l'invio della
  risposta (non aggiunge latenza al client); gli endpoint di stato sono esclusi perché interrogati di continuo.
- **Monitoraggio**: stato calcolato sui casi confermati della versione attiva; "retraining consigliato" se gli
  errori nella finestra raggiungono `MONITOR_MAX_ERRORS` o l'accuracy della finestra scende sotto
  `MONITOR_MIN_ACCURACY` (con almeno `MONITOR_MIN_SAMPLES` casi). Il controllo gira dopo ogni diagnosi confermata;
  ogni transizione (consigliato / rientrato) è scritta una sola volta in `operational_events`, serializzando le
  repliche con un advisory lock di PostgreSQL. Default (finestra 50, 20 errori, accuracy 0,65) scelti sotto
  l'accuracy dell'hold-out (0,73): da tarare con i dati reali.
- **Export dei dati di training**: rimosso (endpoint `GET /admin/training-data/export`, `EXPORT_HMAC_KEY` e la
  sezione nell'interfaccia admin). Il retraining legge i casi confermati direttamente dal database.
- **Nessun dato clinico individuale all'admin**: verificato da un test che chiama tutti gli endpoint GET
  raggiungibili dall'admin e cerca pseudonimo, id della valutazione, nome, valori delle feature e decision
  function, più il 403 su tutti gli endpoint clinici. Unica eccezione prevista: lo pseudonimo nelle richieste
  di migrazione (l'export pseudonimizzato dei dati di training è stato rimosso).
- **Eventi operativi**: all'avvio `operational_events.startup` e `resource_status` = up (down allo spegnimento).

## D19. Retraining e versioni (milestone g) *(AI)*
- **Processo separato**: `POST /admin/models/retrain` inserisce un job `queued` e risponde 202; con
  `RETRAIN_LAUNCHER=subprocess` avvia `python -m app.jobs.retrain --job-id …` come processo staccato (log in
  `backend/models/jobs/<id>.log`). Il job prende la riga con un `UPDATE … WHERE status = 'queued'` atomico: un job
  già eseguito non può ripartire. Un indice unico impedisce due job attivi (409).
- **Due ambienti Python**: l'API usa `requirements.txt` (niente scikit-learn, pandas, matplotlib: verificato che non
  siano installati nel suo venv); il job usa `requirements-retrain.txt` in `backend/.venv-retrain`, con le stesse
  versioni usate per addestrare v1 (scikit-learn 1.9.1, pandas 3.1.2). `matplotlib` e `seaborn` servono solo
  perché `model_training/evaluation.py` li importa; il job non produce grafici.
- **Riuso della pipeline**: il job importa `data`, `task_selection`, `svm_model`, `evaluation` di `model_training`
  e ne chiama le funzioni nello stesso ordine di `train_svm.py` dalla sezione 5 in poi (niente bilanciamento né
  split, D5). La nested CV non viene rieseguita: serve solo come stima, non al modello prodotto.
- **Output**: tutto in `backend/models/<versione>/` (D4): `model.json`, `dev_set.csv` effettivamente usato (i casi
  confermati hanno ID `confirmed-N`, nessun identificativo), risultati della grid search, `retrain_report.json`.
  I test confrontano gli hash di tutti i file di `model_training/results/` prima e dopo ogni retraining.
- **Validazione**: candidato e modello attivo sono valutati sull'hold-out fisso con l'inferenza NumPy del servizio
  (lo stesso codice che servirebbe il modello), dopo aver caricato il candidato con il loader del servizio
  (hash, struttura, colonne). Rifiutato se ha accuracy minore, o accuracy uguale e ROC-AUC minore. Prima della
  valutazione si verifica anche che il JSON esportato riproduca la decision function di scikit-learn (come
  `train_svm.py`).
- **Versioni**: numerate `vN` dopo la più alta tra registro, cartelle esistenti e versione attiva (una cartella di
  un job fallito non viene mai riusata). I candidati rifiutati restano registrati e su disco come traccia, ma non
  si possono approvare. L'approvazione ricontrolla lo SHA-256 del file su disco.
- **Attivazione e rollback**: invariati rispetto a D3, cambio di `MODEL_VERSION` + `MODEL_SHA256` e riavvio. Il
  registro non decide quale versione è attiva: `GET /admin/models` mostra con `active` quella servita
  dall'istanza.
- **Demo**: confermato quanto previsto in D6. Sul DB di sviluppo il job ha prodotto v2 in circa 9 s con l'unico caso
  confermato escluso (record dell'hold-out): stesse task, accuracy 0,7308 e ROC-AUC 0,8084 identiche a v1, quindi
  `candidate`. Il test del candidato peggiore usa i record del development set con l'etichetta invertita.

## D20. Simulatore, hardening e documentazione (milestone h)
- **Simulatore** (`scripts/simulate_patients.py`): accetta solo `holdout_set.csv` (rifiuta qualsiasi altro file, in
  particolare il development set); le password si leggono da variabili d'ambiente o dal terminale, mai dalla riga
  di comando; si ferma se l'account ha una password temporanea o il ruolo sbagliato. Con `--admin` confronta le
  metriche prima e dopo ed esce con errore se non sono aumentate: è lo smoke test end-to-end della Definition of
  Done. La logica è una funzione testata anche contro l'applicazione in-process.
- **Avvisi di configurazione**: con `APP_ENV=production` l'avvio registra un avviso per `/docs` attivo, HSTS spento,
  `LOG_LEVEL=DEBUG` e `RETRAIN_LAUNCHER=subprocess` (in produzione il job va lanciato da un runner separato, in WP3
  un Job Kubernetes). Sono avvisi e non blocchi: in locale e nei test queste impostazioni sono legittime.
- **Script di manutenzione**: `export_openapi.py` (specifica in `docs/openapi.json`), `reencrypt_pii.py` (secondo
  passo della rotazione della chiave PII), `cleanup_tokens.py`.
- **File di WP2 preesistenti**: come da D7, `Dockerfile` e `.github/workflows/container-scan.yml` alla radice non
  sono stati toccati e non ne sono stati aggiunti altri.

## D12. Server in locale
- Gunicorn non funziona su Windows: in locale si usa `uvicorn --workers N`. Il codice non dipende dal server, quindi
  in WP2 si potrà usare Gunicorn con worker Uvicorn.
- **Aggiornamento (WP2)**: nel container resta `python -m app` (Uvicorn con `WORKERS=2`), senza Gunicorn: una
  dipendenza in meno da scansionare, e in Kubernetes si scala aumentando le repliche, non i worker per pod.

# WP2 – Containerizzazione

## D21. Tre immagini *(AI)*
- **Decisione**: tre immagini con build context la radice del repository e un `.dockerignore` a lista bianca:
  | Immagine | Dockerfile | Contenuto | Esposta |
  |---|---|---|---|
  | `secure-cloud/api` | `backend/Dockerfile` | `requirements.txt`, codice dell'API, migrazioni, script | sì (8000, solo rete interna) |
  | `secure-cloud/retrain` | `backend/Dockerfile.retrain` | `requirements-retrain.txt`, codice del backend, `model_training/*.py`, `dev_set.csv`, `holdout_set.csv`, `model.json` v1 | no |
  | `secure-cloud/frontend` | `frontend/Dockerfile` | file statici e configurazione NGINX | sì (8080) |
- **Alternative**: un'immagine unica API + retraining (un solo Dockerfile, il launcher `subprocess` torna a
  funzionare); un Dockerfile con due target. Scartata l'immagine unica: scikit-learn, scipy, pandas e matplotlib
  aggiungono centinaia di MB e CVE all'immagine che riceve traffico e viene scalata, e la grid search
  consumerebbe CPU e memoria dei pod dell'API. Due Dockerfile separati invece di due target per tenere ogni
  immagine leggibile da sola nella relazione; il costo è qualche riga ripetuta.
- **Comune alle immagini Python**: base `python:3.12-slim-trixie` (da fissare per digest prima della scansione
  finale), build in due stadi (il virtualenv si costruisce nel primo, senza pip; nel secondo pip viene rimosso
  anche dall'interprete di sistema), solo wheel (`--only-binary=:all:`, nessun compilatore, nessun `setup.py`
  eseguito), utente `10001` senza shell né home, codice di proprietà di root e precompilato (`compileall`), così il
  container gira con filesystem in sola lettura. `CMD`/`ENTRYPOINT` in forma exec: il processo è PID 1 e riceve
  `SIGTERM`.
- Nessuna immagine contiene `backend/.env`, `secrets/`, test, virtualenv, `dataset/` o il model store: i segreti
  arrivano a runtime (D23).

## D26. Immagini multi-architettura (amd64 + arm64) *(AI)*
- **Decisione**: le tre immagini si costruiscono per `linux/amd64` e `linux/arm64` con `docker buildx bake`
  (`docker-bake.hcl`), producendo un manifest unico per tag: Docker e Kubernetes scaricano l'architettura del nodo.
  I Dockerfile non cambiano: le immagini base (`python:3.12-slim-trixie`, `alpine:3.25`, `postgres:17-alpine`)
  sono già multi-architettura e tutte le dipendenze Python hanno wheel `manylinux aarch64`, quindi con
  `--only-binary=:all:` non si compila nulla neanche in emulazione.
- **Alternative**: un builder `docker-container` dedicato (serviva con il vecchio image store: le immagini
  multi-architettura si potevano solo pubblicare, non caricare); cross-compilazione con `--platform=$BUILDPLATFORM`
  (inutile: non c'è uno stadio di compilazione, il virtualenv deve essere dell'architettura di destinazione).
  Scelto il builder predefinito di Docker Desktop con image store containerd ed emulazione QEMU.
- **Attestazioni**: bake allega SBOM e provenance a ogni immagine (`attest`), che Docker Scout usa direttamente.

## D22. Job di retraining e model store nei container *(AI)*
- **Launcher**: nei container `RETRAIN_LAUNCHER=none` (impostato nell'immagine e nel compose). L'immagine `api` non
  ha scikit-learn, quindi non può lanciare il job come sottoprocesso; `POST /admin/models/retrain` mette il job in
  coda e lo esegue il container `retrain` (`docker compose run --rm retrain --job-id <id>`), che in WP3 diventa un
  Job Kubernetes. Coerente con D10 e con l'avviso di produzione su `subprocess` (D20).
- **Model store**: volume condiviso `models` montato su `/models`, in sola lettura nell'API e in scrittura solo nel
  job e negli script. **Alternativa**: modello dentro l'immagine dell'API (immutabile, scansionata insieme al
  codice), scartata perché ogni promozione richiederebbe build e nuova scansione. La verifica dell'hash all'avvio
  (D3) resta l'unico controllo d'integrità e vale allo stesso modo. Promozione: `MODEL_VERSION`/`MODEL_SHA256` in
  `secrets/backend.env` e ricreazione del container `api` (in WP3: PVC + rolling update).
- **Script di manutenzione**: servizio `tools` con l'immagine `retrain` (contiene `model_training/results/model.json`
  per `register_model.py`); `secrets/backend.env` è montato come `backend/.env` perché `setup_db.py`,
  `generate_secrets.py` e `register_model.py --activate` scrivono lì.

## D23. Rete, segreti e hardening del compose *(AI)*
- **Reti**: `public` (solo il frontend, con la porta pubblicata su `127.0.0.1:8080`), `app` interna (frontend ↔ api),
  `data` interna (api, retrain, tools ↔ db). API, database e job non hanno uscita verso internet; il database non
  pubblica porte.
- **Proxy**: `FORWARDED_ALLOW_IPS` è la sottorete della rete `app` (`172.30.1.0/24`): l'API accetta
  `X-Forwarded-For` solo da NGINX, che lo sovrascrive con l'indirizzo del client. Il rate limit per IP del login
  non si aggira con un header falso. In locale, dietro il port forwarding di Docker Desktop, tutti i client
  dell'host appaiono con lo stesso indirizzo.
- **Segreti**: `secrets/pg_superuser.txt` (secret di compose, letto da Postgres con `POSTGRES_PASSWORD_FILE`) e
  `secrets/backend.env` (`env_file` di api e retrain). Cartella esclusa da git e dal build context.
  **Limite noto**: il file unico dà all'API anche `MIGRATOR_PASSWORD` e `RETRAIN_JOB_PASSWORD`, che non usa. In WP3
  i Secret Kubernetes vanno separati per carico di lavoro (API, job, migrazioni).
- **Hardening**: `read_only: true` con `/tmp` in tmpfs, `cap_drop: [ALL]`, `no-new-privileges` per api, frontend,
  retrain e tools. Postgres tiene solo le capability che servono al suo entrypoint per passare all'utente
  `postgres`.

## D24. Frontend servito da NGINX *(AI)*
- **Decisione**: `alpine:3.25` + pacchetto `nginx` di Alpine (utente `nginx`, uid 100, porta 8080) con i file
  statici copiati e una configurazione propria (`frontend/nginx/`, compreso `nginx.conf`: pid e file temporanei in
  `/tmp`, log su stdout/stderr, come `nginx-unprivileged`). Avvio `nginx -e stderr -g "daemon off;"`, PID 1.
  Inizialmente era `nginxinc/nginx-unprivileged`, sostituita per le CVE (D27).
- **Alternativa**: `python:3.12-slim` + `CMD ["python", "dev_server.py"]`, scartata: `http.server` è sconsigliato in
  produzione (nessun limite su body e timeout, risposta del backend letta tutta in memoria), e l'immagine
  conterrebbe un interprete Python intero solo per servire file statici, con più CVE.
- **Configurazione**: stessi header di `dev_server.py` più `Referrer-Policy`, `Permissions-Policy`, COOP/CORP e la
  CSP come header (con `frame-ancestors`, che il `<meta>` non supporta); proxy di `/api/`, `/healthz`, `/readyz`,
  `/version` verso `api:8000` con il DNS di Docker risolto a ogni richiesta (segue i riavvii e
  `--scale api=N`). In WP3 il proxy lo fa l'Ingress e quei due blocchi si tolgono; HSTS va dove termina il TLS.

## D25. Analisi delle vulnerabilità *(AI)*
- **Locale (deliverable WP2)**: Docker Scout su ciascuna immagine con `scripts/scout-scan.ps1` (SBOM, quickview,
  CVE in markdown e SARIF, CVE high/critical con fix, raccomandazioni sull'immagine base, confronto tra tag). I
  report finiscono in `reports/scout/<etichetta>/` per il confronto prima/dopo.
- **CI**: `container-scan.yml` costruisce le tre immagini (matrice) e le analizza con Docker Scout, lo stesso
  strumento usato in locale: report completo nel riepilogo del job e come artifact SARIF, pipeline che fallisce per
  CVE high/critical con una patch disponibile. Scout richiede il login a Docker Hub: secret del repository
  `DOCKERHUB_USERNAME` e `DOCKERHUB_TOKEN` (personal access token in sola lettura).
- **Multi-architettura**: le CVE dei pacchetti del sistema operativo possono differire tra amd64 e arm64, quindi la
  CI scansiona entrambe le piattaforme di ogni immagine.

## D27. Correzione delle CVE della scansione iniziale *(AI)*
- **Punto di partenza**: `reports/scout/before/`. Tutte le CVE high/critical con fix sono nei pacchetti del sistema
  operativo, nessuna nelle dipendenze Python: `api` e `retrain` 0C/5H (openssl 3.5.9, glibc deb13u5), `frontend`
  14C/38H (curl, nginx, zlib, brotli e libxslt in CISA KEV, openssl, expat, libxml2, musl, busybox).
- **Immagini Python**: `apt-get upgrade` nello stadio runtime, con le liste apt rimosse nello stesso layer. Il tag
  `python:3.12-slim-trixie` era già il più recente, ma esce in ritardo rispetto all'archivio di sicurezza Debian
  (openssl 3.5.10-1~deb13u1, glibc 2.41-12+deb13u6). **Alternativa** suggerita da Scout: `python:alpine`
  (Python 3.15, musl), scartata: cambia runtime e libc sotto scikit-learn/numpy.
- **Frontend**: tutti i tag di `nginx-unprivileged` (anche `-slim` e mainline) sono su Alpine 3.24, dove musl e
  busybox non hanno ancora il pacchetto corretto, e la variante completa porta curl, libxslt, libxml2, expat e
  brotli solo per moduli NGINX non usati. Base `alpine:3.25` + `apk upgrade` + `nginx`: 18 pacchetti, tutti alla
  versione corretta.
- **Manutenzione**: le correzioni entrano solo ricostruendo (`--pull --no-cache`); la CI (grype settimanale) segnala
  quando serve. Prima della scansione finale le basi vanno fissate per digest e i report rigenerati in
  `reports/scout/after/`.
- **Triage**: pacchetto del sistema operativo → immagine base aggiornata o più piccola; pacchetto Python →
  aggiornamento in `requirements*.txt` e nuova esecuzione di test e simulatore; nessuna patch → rischio accettato
  e motivato, valutando se il codice vulnerabile è raggiungibile (per esempio `retrain` non è esposta e non ha
  accesso a internet).

# WP3 – Kubernetes

## D28. Cluster, manifest e script *(AI)*
- **Decisione**: cluster locale con kind (1 control plane + 2 worker), manifest in `k8s/` composti con Kustomize (già in
  `kubectl`), avvio con `scripts/k8s-up.ps1`. Istruzioni e risultati dei test in `k8s/README.md`.
- **Alternative**: Kubernetes di Docker Desktop e minikube, scartati perché la topologia non è descritta in un file del
  repository; Helm, scartato perché c'è un solo ambiente e i template avrebbero reso i manifest meno leggibili.
- **Configurazione con hash nel nome** (`configMapGenerator`): cambiare il modello attivo crea una nuova ConfigMap e
  quindi un rolling update; `kubectl rollout undo` torna anche alla configurazione precedente.
- **Secret separati per carico di lavoro** (limite noto di D23 risolto): l'API non riceve più le password di migrator,
  retraining e superuser. Sono creati da `secrets/` senza passare da file nel repository o dalla riga di comando.
- **Hardening**: i due namespace applicano il profilo Pod Security `restricted`; filesystem in sola lettura, nessuna
  capability (solo `NET_BIND_SERVICE` per NGINX), nessun token di Kubernetes nei pod dell'applicazione. Postgres parte
  direttamente come utente `postgres`, senza le capability che servivano in Compose.
- **`.gitattributes`**: `model.json` ha in git terminatori LF e nella copia di lavoro Windows CRLF, quindi SHA-256
  diversi. Il modello registrato è quello con CRLF: il checkout è fissato così su ogni sistema.

## D29. Ingress controller *(AI)*
- **Decisione**: F5 NGINX Ingress Controller (open source) con `VirtualServer` e `Policy`. ingress-nginx, quello della
  comunità, è stato ritirato nel 2026.
- **RBAC ridotto**: il ClusterRole distribuito con il controller legge tutti i Secret del cluster. Qui VirtualServer e
  certificato sono nel namespace del controller, che legge solo i Secret di quello: se il componente esposto viene
  compromesso non ottiene password e chiavi dell'applicazione.
- **Rate limit** per indirizzo e per replica del controller: 100 r/s sul servizio, 1 r/s sul login (429). I limiti per
  IP e username dell'API (D15) restano: questo evita che una raffica di login consumi CPU e memoria con Argon2.
- **`X-Forwarded-For` sovrascritto** con l'indirizzo reale, come in D24. `/healthz` non è esposto; `/readyz` e
  `/version` sì, perché li usa la pagina web.
- **Frontend**: in Kubernetes serve solo i file statici; la configurazione senza proxy arriva da una ConfigMap,
  l'immagine è la stessa di Compose.

## D30. Applicazione delle NetworkPolicy *(AI)*
- **Problema**: il CNI di kind usa il modulo del kernel `nft_queue`. Dove manca, le NetworkPolicy vengono accettate ma
  **non applicate**, senza errori: nella prima prova ogni pod raggiungeva il database.
- **Decisione**: kube-router solo come firewall (iptables e ipset), accanto al CNI. **Alternativa**: Calico, che avrebbe
  sostituito tutta la rete del cluster. `k8s-up.ps1` controlla alla fine che un flusso vietato sia davvero bloccato.

## D31. Retraining nel cluster *(AI)*
- **Decisione**: un CronJob ogni 5 minuti lancia `app.jobs.retrain --next`, che esegue il job in coda se c'è.
  **Alternativa**: far creare il Job all'API, scartata perché il componente esposto avrebbe avuto permessi sul cluster.
- `--next` chiude come `failed` i job `running` da più di un'ora: se il container viene terminato a metà, il vincolo
  "un solo job attivo" bloccherebbe ogni richiesta successiva. Il CronJob interrompe i job dopo 30 minuti.

## D32. Polling agent *(AI)*
- **Decisione**: `app.jobs.poll` interroga `/readyz` ogni 10 s e scrive in `resource_status` (componente `service`). Due
  repliche, attiva quella che tiene un advisory lock di PostgreSQL su `log_db` (stessa tecnica di D18). Se `log_db` non
  risponde, i campioni restano in memoria e vengono scritti dopo con il loro orario: sono proprio quelli del guasto.
- `scripts/sla_report.py` calcola disponibilità e durata delle interruzioni nella finestra lun-ven 8-18; i periodi senza
  campioni sono riportati come non monitorati, non come disponibilità.

## D33. Database e disaster recovery *(AI)*
- **Decisione**: una sola istanza PostgreSQL (StatefulSet con PVC), come in WP2, e copia asincrona di `credentials_db` e
  `patients_db` ogni 30 minuti su un volume di un altro nodo; `log_db` è escluso, come da report. Perdita massima di
  dati: 30 minuti. **Alternativa**: PostgreSQL replicato con un operatore (CloudNativePG), che eliminerebbe l'ultimo
  punto di guasto singolo: rimandato per contenere la complessità.

## D34. Connessioni e scaling *(AI)*
- **Un worker per pod** (D12): l'HPA scala i pod da 3 a 8. Pool di 5+3 connessioni per database: con 8 pod più quello
  del rolling update sono 72 per utente, sotto il limite di 100; `max_connections` è 320.
- **Keep-alive**: Uvicorn chiudeva le connessioni inattive dopo 5 s, NGINX le riusa fino a 60 s; sotto carico è
  comparso un 502. `KEEPALIVE_TIMEOUT_S=75` fa chiudere sempre a NGINX.
