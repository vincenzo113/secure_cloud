# Sicurezza del backend

Come il backend realizza i requisiti di sicurezza del progetto. Il perimetro (firewall, NGINX, TLS, rate limiting
globale) è fuori ambito (WP3): qui si descrive cosa fa il servizio, che vive nella trusted zone dietro il reverse
proxy. Le motivazioni delle scelte sono in [`DECISIONS.md`](DECISIONS.md), i test che le verificano in `tests/`.

## 1. Attori e autorizzazione

| Attore | Cosa può fare | Come è imposto |
|---|---|---|
| Paziente | nulla (nessun account): l'invio dei suoi dati è simulato | — |
| Medico | lettura/scrittura solo sui **propri** pazienti; richiesta di migrazione | `require_role("doctor")` + filtro per proprietario in **ogni** query del service layer |
| Amministratore | account dei medici, migrazioni, metriche aggregate, modelli, export pseudonimizzato | `require_role("admin")`; nessun endpoint admin legge cartelle cliniche; 403 sugli endpoint clinici |

- **Autorizzazione a livello di oggetto (BOLA)**: un paziente o una valutazione di un altro medico produce lo
  stesso 404 di un oggetto inesistente, con lo stesso corpo (non se ne rivela l'esistenza). Test:
  `test_doctor.py::test_other_doctors_objects_are_not_found` su tutti e 7 gli endpoint che ricevono un id.
- **Ruolo verificato sul DB**: a ogni richiesta il ruolo usato è quello dell'account in `credentials_db`; un token
  con un ruolo diverso da quello reale è rifiutato.
- **Amministratore senza dati clinici**: `test_admin.py::test_no_admin_endpoint_returns_individual_clinical_data`
  chiama tutti gli endpoint GET raggiungibili dall'admin e cerca pseudonimo, id della valutazione, nome, valori
  delle feature e della decision function. Eccezioni previste dal progetto: lo pseudonimo nelle richieste di
  migrazione e le feature pseudonimizzate dell'export di training.

## 2. Autenticazione

- **Password**: Argon2id (RFC 9106: t=3, 64 MiB, p=4), mai salvate né registrate in chiaro; politica di 12–128
  caratteri; rehash automatico se cambiano i parametri.
- **Access token**: JWT HMAC (HS256/384/512, scelto da configurazione; `none` e algoritmi asimmetrici rifiutati),
  15 minuti, claim `sub, role, iat, exp, jti, iss, aud`, `kid` per la rotazione della chiave. Chiave solo da
  variabile d'ambiente (≥ 32 byte).
- **Revoca immediata su tutte le repliche**: a ogni richiesta si verifica in DB che l'account sia attivo, che il
  `jti` non sia revocato (logout) e che il token sia stato emesso dopo l'ultimo cambio/reset della password (con
  precisione al millisecondo).
- **Refresh token**: opachi (256 bit), salvati solo come SHA-256, 12 ore, ruotati a ogni uso; il riuso di un token
  già ruotato revoca l'intera famiglia (rilevamento di furto).
- **Brute force**: blocco temporaneo dell'account dopo 5 fallimenti consecutivi (contatore atomico in DB, valido
  tra repliche); rate limiting del login per IP e per username (finestra di 60 s in DB, 429 con `Retry-After`).
- **Niente enumerazione degli utenti**: stesso 401 e stesso costo (hash fittizio) per utente inesistente, password
  errata, account bloccato o disattivato.
- **Password temporanee**: create dall'admin (creazione account o reset), restituite una sola volta, cambio
  obbligatorio; fino al cambio l'account può usare solo `me`, `change-password` e `logout`.

## 3. Protezione dei dati

- **Separazione dei dati** in tre database con tre utenti diversi (limita il danno di una violazione):
  `credentials_db` (account), `patients_db` (dati clinici pseudonimizzati), `log_db` (audit ed eventi).
- **Privilegi minimi** (vedi tabella): ogni utente applicativo si connette solo al proprio database, non può creare
  oggetti e non ha `DELETE` sui dati che non devono essere cancellati. L'API non usa mai l'owner né il superuser.

| Utente | Database | Privilegi |
|---|---|---|
| `cred_app` | credentials_db | `SELECT, INSERT, UPDATE` su account e refresh token; `DELETE` solo su revoche e tentativi scaduti |
| `patients_app` | patients_db | `SELECT, INSERT, UPDATE` (nessun `DELETE`) |
| `log_app` | log_db | solo `SELECT, INSERT` |
| `retrain_job` | patients_db | scrive solo `retrain_jobs` e `model_versions`; legge solo 4 colonne di `assessments` (id, feature, versione dello schema, etichetta confermata) |
| `sc_migrator` | tutti (owner) | solo migrazioni e manutenzione; credenziali mai date all'API |

- **Log append-only**: oltre ai privilegi, un trigger blocca `UPDATE`, `DELETE` e `TRUNCATE` per qualunque utente,
  owner compreso (`test_db.py`). Limite noto: l'owner potrebbe rimuovere il trigger, quindi le sue credenziali
  restano fuori dal servizio.
- **Pseudonimizzazione**: il paziente è identificato da un UUID casuale. Nome e data di nascita sono facoltativi e
  **cifrati a livello di colonna** (AES-256-GCM, chiave da variabile d'ambiente con id per la rotazione, id del
  paziente come dato associato: un dato cifrato copiato su un altro paziente non si decifra).
- **Export di training**: id del paziente sostituito da HMAC-SHA256 con chiave segreta; nessuna data, nessun dato
  identificativo, nessun id di medico o valutazione.
- **Retraining**: il dataset del job contiene solo feature ed etichette, senza alcun identificativo.

## 4. Validazione dell'input (OWASP: mass assignment, injection)

- Schemi Pydantic separati per input e output; tutti gli input rifiutano campi sconosciuti (`extra="forbid"`):
  proprietario, predizione, date e autore non sono impostabili dal client.
- Il record DARWIN deve avere esattamente le 450 colonne, valori numerici finiti (rifiutati stringhe, booleani,
  `null`, `NaN`, `Infinity`) e dentro i range plausibili ricavati dal dataset; in caso di errore nulla viene
  salvato.
- Limite di 64 KB sul corpo delle richieste (413), anche per richieste chunked.
- Solo query parametrizzate (SQLAlchemy); gli unici statement DDL composti a mano (`setup_db.py`, migrazioni)
  usano nomi quotati e password generate dal sistema.
- Le risposte 422 non riportano mai i valori ricevuti (password o feature cliniche), a differenza del
  comportamento predefinito di FastAPI.

## 5. Esposizione dei dati (OWASP: excessive data exposure)

- Gli output non contengono campi interni: hash, id del medico proprietario, dati cifrati, versione dello schema,
  latenze.
- L'elenco delle valutazioni non include le feature (solo il dettaglio, per il medico proprietario).
- Gli errori 500 restituiscono un messaggio generico con il solo request id; nessuna pagina di debug in nessun
  ambiente; `/docs` e `/openapi.json` disattivati di default (`DOCS_ENABLED`).
- `/readyz` dice solo `ok`/`fail` per componente; il motivo va nel log.

## 6. Audit trail e log

- **Audit** (`log_db.audit_events`): ogni lettura e scrittura di dati clinici (anche negata), ogni login, refresh,
  logout e cambio password, ogni azione amministrativa. Per ogni evento: attore e ruolo, azione, risorsa
  (pseudonimo), esito (`success`, `denied`, `not_found`, `invalid`, `conflict`…), IP, request id, quando. Mai
  valori clinici, nomi, password o token (verificato dai test). Se `log_db` non è raggiungibile la richiesta non
  fallisce e l'evento va nel log applicativo (`audit write failed`), così da poterlo recuperare.
- **Log applicativi**: JSON su stdout, con request id e id dell'istanza; il log di accesso usa il template della
  route (`/api/v1/patients/{patient_id}`), mai l'URL reale né la query string; i logger delle librerie HTTP sono
  limitati a WARNING perché scriverebbero URL completi.
- **Request id**: `X-Request-ID` propagato se ben formato (8–64 caratteri `[A-Za-z0-9._-]`), altrimenti
  rigenerato; restituito in ogni risposta e scritto in audit, metriche e log.

## 7. Header e configurazione

- Header su ogni risposta: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`,
  `Referrer-Policy: no-referrer`, `Cache-Control: no-store`, `Content-Security-Policy: default-src 'none'`,
  `Cross-Origin-Opener-Policy` e `-Resource-Policy`, `Permissions-Policy`; HSTS attivabile (`HSTS_ENABLED`).
  L'header `Server` di Uvicorn è disattivato.
- CORS solo verso le origini configurate (`CORS_ORIGINS`, `*` rifiutato), senza credenziali.
- Segreti solo da variabili d'ambiente (o `backend/.env`, escluso dal versionamento); nessun segreto ha un valore
  predefinito: senza `JWT_SECRET`, chiavi PII, password dei DB, `MODEL_SHA256` il servizio non parte.
  `.env.example` contiene solo nomi e valori non sensibili. I segreti nei test sono valori fissi di prova.
- Avvisi all'avvio in produzione per configurazioni rischiose (`/docs` attivo, HSTS spento, log DEBUG, job di
  retraining lanciato sull'host dell'API).

## 8. Integrità del modello

- Il servizio carica la versione configurata solo se lo SHA-256 del file coincide con `MODEL_SHA256`; file
  mancante, alterato, strutturalmente incoerente o di un'altra versione → il servizio non parte.
- `model.json` contiene solo numeri e stringhe (niente pickle: nessuna esecuzione di codice al caricamento).
- Un candidato del retraining è registrato con il suo SHA-256; l'approvazione ricontrolla l'hash del file su disco.
- Il job di retraining gira in un processo separato con un utente DB dai privilegi minimi e non scrive in
  `model_training/`.

## 9. OWASP API Security Top 10 (2023)

| Rischio | Contromisure nel backend |
|---|---|
| API1 Broken Object Level Authorization | filtro per proprietario in ogni query; 404 indistinguibile; test su tutti gli endpoint con id |
| API2 Broken Authentication | Argon2id, JWT brevi con revoca in DB, refresh ruotati con rilevamento del riuso, blocco e rate limit del login, errori indistinguibili |
| API3 Broken Object Property Level Authorization | schemi di input con `extra="forbid"`, schemi di output separati senza campi interni |
| API4 Unrestricted Resource Consumption | limite del corpo, paginazione con `limit` ≤ 100, rate limit del login, timeout su connessioni, pool e query; il rate limiting globale è del perimetro (WP3) |
| API5 Broken Function Level Authorization | `require_role` su ogni router; test che il medico riceva 403 su tutti gli endpoint admin e l'admin su quelli clinici |
| API6 Unrestricted Access to Sensitive Business Flows | retraining: un solo job alla volta; migrazioni: una sola richiesta pendente per paziente e approvazione dell'admin |
| API7 Server Side Request Forgery | il servizio non effettua richieste verso URL forniti dal client |
| API8 Security Misconfiguration | header di sicurezza, CORS ristretto, niente debug, `/docs` disattivabile, avvisi di configurazione in produzione |
| API9 Improper Inventory Management | API versionata (`/api/v1`), specifica OpenAPI esportata e documentata |
| API10 Unsafe Consumption of APIs | nessuna API di terze parti consumata; l'unico artefatto esterno (il modello) è verificato con SHA-256 |

## 10. Limiti noti

- Il rate limiting del login per username permette a un attaccante di bloccare temporaneamente il login di un
  utente noto: è il compromesso accettato per fermare il brute force distribuito.
- Il proprietario dei database (`sc_migrator`) può rimuovere il trigger append-only.
- TLS, firewall e rate limiting globale sono responsabilità dell'infrastruttura (WP3).
- Le soglie del monitoraggio del modello sono valori iniziali da tarare con i dati reali.
