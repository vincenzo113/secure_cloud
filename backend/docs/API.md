# API del backend

Specifica completa e sempre aggiornata: [`openapi.json`](openapi.json), generata dal codice con
`python scripts/export_openapi.py`. Con `DOCS_ENABLED=true` è navigabile anche su `/docs` (Swagger UI) e `/redoc`.

## Convenzioni

- Base: `http://<host>:<porta>`; tutte le API applicative sono sotto `/api/v1`.
- Autenticazione: header `Authorization: Bearer <access_token>` (token da `POST /api/v1/auth/login`).
- Corpo e risposte in JSON (tranne l'export, in CSV). I campi sconosciuti nel corpo sono rifiutati (422).
- Ogni risposta ha l'header `X-Request-ID` (quello ricevuto, se ben formato, altrimenti uno nuovo): citarlo nelle
  segnalazioni permette di ritrovare la richiesta nei log e nell'audit trail.
- Errori: `{"detail": "messaggio"}`; per la validazione `{"detail": [{"loc": [...], "msg": "...", "type": "..."}]}`,
  senza mai i valori inviati.

| Codice | Significato |
|---|---|
| 401 | token mancante, scaduto, manomesso o revocato; credenziali errate (sempre lo stesso messaggio) |
| 403 | ruolo sbagliato, oppure password temporanea da cambiare (`Password change required`) |
| 404 | risorsa inesistente **o di un altro medico** (stessa risposta) |
| 409 | conflitto di stato (richiesta già pendente, job già in corso, versione non approvabile) |
| 413 | corpo oltre `MAX_BODY_BYTES` (64 KB) |
| 422 | input non valido: nulla viene salvato |
| 429 | troppi tentativi di login (`Retry-After` in secondi) |

## Stato del servizio (senza autenticazione)

| Metodo e percorso | Descrizione |
|---|---|
| `GET /healthz` | il processo risponde: `{"status": "ok"}` |
| `GET /readyz` | modello caricato e database raggiungibili: 200 `{"status": "ready", "checks": {"model": "ok", "credentials_db": "ok", "patients_db": "ok", "log_db": "ok"}}`, altrimenti 503 con `fail` sul componente |
| `GET /version` | `{"app_version": "0.1.0", "api_version": "v1", "model_version": "v1"}` |

## Autenticazione (`/api/v1/auth`)

### `POST /auth/login`
```json
{"username": "dr.rossi", "password": "••••••••••••"}
```
Risposta 200:
```json
{"access_token": "eyJ…", "token_type": "bearer", "expires_in": 900,
 "refresh_token": "Xq3…", "refresh_expires_in": 43200, "must_change_password": false}
```
401 identico per utente inesistente, password errata, account bloccato o disattivato; 429 oltre il limite di
tentativi. Con `must_change_password: true` l'account può usare solo `me`, `change-password` e `logout`.

### `POST /auth/refresh`
`{"refresh_token": "Xq3…"}` → nuova coppia di token (stesso formato del login). Il refresh token presentato non
vale più; ripresentarlo revoca tutta la catena di sessioni nata da quel login.

### `POST /auth/logout`
Con il Bearer token; corpo facoltativo `{"refresh_token": "Xq3…"}`. Risposta 204: access token e refresh token
revocati.

### `GET /auth/me`
```json
{"id": "6f1c…", "username": "dr.rossi", "display_name": "Dr. Mario Rossi", "role": "doctor",
 "must_change_password": false}
```

### `POST /auth/change-password`
`{"current_password": "…", "new_password": "…"}` → nuova coppia di token; tutte le altre sessioni sono chiuse.
403 se la password attuale è errata, 422 se la nuova non rispetta la politica (12–128 caratteri, non contiene lo
username, non ripetitiva).

## Area medico (ruolo `doctor`)

### `POST /patients` (201)
```json
{"identity": {"name": "Mario Rossi", "birth_date": "1948-05-17"}}
```
`identity` è facoltativo (`{}` crea un paziente solo pseudonimo). Risposta:
```json
{"id": "4c540ec8-12f2-44c5-a867-faec6dd07e85", "created_at": "…", "updated_at": "…", "assessments": 0,
 "identity": {"name": "Mario Rossi", "birth_date": "1948-05-17"}}
```
`id` è lo pseudonimo del paziente.

### `GET /patients?limit=50&offset=0` · `GET /patients/{patient_id}`
Solo i pazienti del medico autenticato (`limit` 1–100).

### `POST /patients/{patient_id}/assessments` (201)
Il record completo del test DARWIN: le 450 colonne con i nomi del dataset.
```json
{"features": {"air_time1": 5160, "disp_index1": 0.000013, "gmrt_in_air1": 120.8, "…": "…",
              "total_time25": 70710}}
```
Risposta (predizione sincrona, salvata insieme al record):
```json
{"id": "a9e2…", "patient_id": "4c54…", "class": "P", "confidence": 0.6458, "prob_P": 0.6458,
 "decision": 0.0759, "model_version": "v1", "created_at": "2026-12-01T16:21:54Z", "confirmed_diagnosis": null}
```
- `class`: `P` se la decision function dell'SVM è > 0, altrimenti `H`;
- `confidence`: probabilità calibrata (Platt) della classe predetta; `prob_P`: probabilità di `P`.

422 (e nulla salvato) se mancano colonne, ce ne sono in più, un valore non è un numero, è `NaN`/`Infinity` o è
fuori dal range plausibile, ad esempio:
```json
{"detail": [{"loc": ["body"], "msg": "Value error, missing features: air_time23; NaN or infinite values: air_time1",
             "type": "value_error"}]}
```

### `GET /patients/{patient_id}/assessments` · `GET /assessments/{assessment_id}`
L'elenco non contiene le feature; il dettaglio sì (campo `features`).

### `PUT /assessments/{assessment_id}/confirmed-diagnosis`
`{"label": "H"}` oppure `{"label": "P"}` dopo la visita; inviarla di nuovo la corregge. La risposta ha
`"confirmed_diagnosis": {"label": "P", "confirmed_at": "…"}`.

### Migrazione di un paziente
| Metodo e percorso | Descrizione |
|---|---|
| `GET /doctors` | altri medici attivi: `[{"id": "…", "display_name": "Dr. Bianchi"}]` |
| `POST /patients/{patient_id}/migration-requests` | `{"to_doctor_id": "…"}` → 201 richiesta `pending`; 409 se ce n'è già una; 422 se il destinatario non è un altro medico attivo |
| `GET /migration-requests` | richieste fatte dal medico |
| `POST /migration-requests/{request_id}/cancel` | annulla una richiesta pendente |

Formato di una richiesta:
```json
{"id": "…", "patient_id": "…", "from_doctor": {"id": "…", "display_name": "Dr. Rossi"},
 "to_doctor": {"id": "…", "display_name": "Dr. Bianchi"}, "status": "pending",
 "requested_at": "…", "decided_at": null}
```

## Area amministratore (ruolo `admin`)

Nessun endpoint restituisce dati clinici di un singolo paziente.

### Account dei medici
| Metodo e percorso | Descrizione |
|---|---|
| `GET /admin/doctors` | account medico con stato (`is_active`, `must_change_password`, `locked`) |
| `POST /admin/doctors` | `{"username": "dr.bianchi", "display_name": "Dr. Bianchi"}` → 201 con `temporary_password` (mostrata una sola volta) |
| `POST /admin/doctors/{id}/deactivate` · `/reactivate` | disattivazione (chiude tutte le sessioni) e riattivazione; nessuna cancellazione |
| `POST /admin/doctors/{id}/reset-password` | nuova password temporanea, sessioni chiuse |

### Migrazioni
`GET /admin/migration-requests?status=pending` (solo pseudonimo e nomi dei medici),
`POST /admin/migration-requests/{id}/approve` (il paziente passa al destinatario; 409 se non più pendente o se il
paziente ha cambiato proprietario, 422 se il destinatario non è più attivo), `POST …/{id}/reject`.

### `GET /admin/metrics?hours=24`
```json
{"period_hours": 24, "generated_at": "…", "predictions_total": 1240, "confirmed_total": 310,
 "predictions_by_version": {"v1": 1240}, "predicted_class_distribution": {"H": 610, "P": 630},
 "active_model": {"model_version": "v1", "window_size": 50,
   "overall": {"n": 310, "tp": 118, "tn": 109, "fp": 46, "fn": 37, "accuracy": 0.732, "sensitivity": 0.761,
               "specificity": 0.703, "errors": 83},
   "window": {"n": 50, "…": "…"}},
 "latency_ms": {"predictions_in_period": 412, "request_p50": 5.3, "request_p95": 9.8,
                "inference_p50": 0.11, "inference_p95": 0.14},
 "requests": {"total": 5100, "server_errors": 0, "client_errors": 37, "server_error_rate": 0.0,
              "client_error_rate": 0.0073}}
```
Sensibilità = recall di `P`, specificità = recall di `H`, calcolate sui casi con diagnosi confermata.

### `GET /admin/model/status`
```json
{"model_version": "v1", "sha256": "9fd47b…", "state": "retraining_recommended",
 "reasons": ["21 errors in the last 50 confirmed cases (threshold 20)"],
 "overall": {"…": "…"}, "window": {"…": "…"},
 "thresholds": {"window": 50, "max_errors": 20, "min_accuracy": 0.65, "min_samples": 20},
 "registry_status": "approved", "last_transition_at": "…"}
```

### Modelli e retraining
| Metodo e percorso | Descrizione |
|---|---|
| `GET /admin/models` | versioni registrate: stato (`candidate`, `rejected`, `approved`), SHA-256, metriche sull'hold-out, confronto con la versione precedente, `active` per quella servita |
| `POST /admin/models/retrain` | 202 `{"id": "…", "status": "queued", …}`: il job gira in un processo separato; 409 se ce n'è già uno in corso |
| `GET /admin/retrain-jobs` · `GET /admin/retrain-jobs/{id}` | stato dei job (`queued`, `running`, `succeeded`, `failed`), versione prodotta, errore |
| `POST /admin/models/{version}/approve` | `candidate` → `approved` (409 se rifiutato o se il file su disco è cambiato). Il modello diventa attivo solo riavviando con la nuova configurazione (`RUNBOOK.md`) |

### `GET /admin/training-data/export`
CSV `ID, <450 feature>, class` con i soli casi confermati; `ID` = HMAC-SHA256 dell'id del paziente. Header
`X-Record-Count` con il numero di record.
