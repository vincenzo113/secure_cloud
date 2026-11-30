# Secure Cloud Computing Project - Group 04

**Track:** Discriminating healthy subjects from Alzheimer's disease patients

**Members:** Vincenzo Ragone (IE22700030), Silvio Ventura (IE22700072)

## Abstract

This project delivers a machine learning classifier that distinguishes healthy subjects from Alzheimer's disease patients, offered as a SaaS web app on a secure cloud infrastructure. The model is trained offline, containerized with Docker, checked and patched with Docker Scout, stress tested with `wrk` and deployed on a Kubernetes cluster secured with NGINX. The service is designed for about 50,000 customers and up to 5,000 requests per minute, with a response time under 1 second and availability of at least 99.5% during working hours (8:00-18:00, Monday to Friday).

## Backend Architecture (Phase 1)

- **12-Factor Configuration:** configured via environment variables (see `.env.example`).
- **Three Separated Data Stores:**
  1. `CREDENTIALS_DB_URL`: `users`, `model_registry`, `retraining_jobs`
  2. `PATIENTS_DB_URL`: `patients` (pseudonymized, no PII), `predictions`, `migration_requests`
  3. `LOG_DB_URL`: `events`, `resource_samples` (append-only: application exposes only `INSERT`/`SELECT`; see `alembic/log/postgres_append_only_role.sql` for the PostgreSQL least-privilege role).

### Python Version Note for Future Dockerfile
The pre-trained bundle `model/svm_alzheimer_v1.joblib` was serialized with **Python `3.14.2`** and `scikit-learn==1.9.1`, `numpy==2.5.5`, `pandas==3.1.1`, `joblib==1.6.0`, `scipy==1.18.1`.
- The future `Dockerfile` should use **Python 3.14** (matching the training runtime, provided the pinned packages have wheels/builds for it) or **Python 3.12** (the local `venv` runtime, verified by automated tests to reproduce identical `prob_P` values within `1e-9` with the pinned ML libraries).
- At startup, the backend checks `bundle["versions"]` against runtime versions and logs a `WARNING` on any mismatch without silently ignoring drift.

### Database Migrations (Alembic Multi-DB)
```bash
alembic -n credentials upgrade head
alembic -n patients upgrade head
alembic -n log upgrade head
```
For PostgreSQL production deployments, apply `alembic/log/postgres_append_only_role.sql` after upgrading `log` so the runtime writer role has strictly `INSERT` and `SELECT` privileges.
