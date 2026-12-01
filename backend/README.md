# Backend – SaaS di classificazione Alzheimer (DARWIN)

API REST (FastAPI) e job di retraining del servizio che classifica soggetti sani (H) e pazienti Alzheimer (P) a
partire dai 25 task di scrittura del dataset DARWIN, con il modello SVM di `model_training/`.

- Repliche stateless, tutto lo stato in tre database PostgreSQL separati (credenziali, pazienti, log append-only),
  ciascuno con il proprio utente a privilegi minimi.
- Medici: pazienti pseudonimizzati, predizione sincrona sulle 450 feature, diagnosi confermata, richieste di
  migrazione. Amministratori: account, migrazioni, metriche aggregate, monitoraggio del modello, retraining e
  versioni, export pseudonimizzato; mai dati clinici individuali.
- Configurazione e segreti solo da variabili d'ambiente.

| Documento | Contenuto |
|---|---|
| [docs/RUNBOOK.md](docs/RUNBOOK.md) | installazione, avvio, test, retraining, promozione/rollback, rotazione delle chiavi |
| [docs/API.md](docs/API.md) · [docs/openapi.json](docs/openapi.json) | endpoint con esempi, specifica OpenAPI |
| [docs/SECURITY.md](docs/SECURITY.md) | come sono realizzati i requisiti di sicurezza (OWASP API Top 10) |
| [docs/DECISIONS.md](docs/DECISIONS.md) | decisioni di progetto e ipotesi |
| [docs/PLAN.md](docs/PLAN.md) | piano, milestone e schema dei database |
| [docs/AI_LOG.md](docs/AI_LOG.md) | registro delle scelte fatte con il supporto dell'AI |

Avvio rapido (dopo l'installazione descritta nel runbook):

```powershell
.venv\Scripts\python.exe -m app
```
