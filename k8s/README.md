# Kubernetes (WP3)

Porta su un cluster Kubernetes i container di WP2, seguendo l'architettura logica del report. Le scelte e le
alternative sono in [`DECISIONS.md`](../backend/docs/DECISIONS.md) D28-D34.

```
                     namespace nginx-ingress (DMZ)        namespace secure-cloud (trusted zone)
                    ┌───────────────────────────┐   ┌──────────────────────────────────────────────┐
browser ── 80/443 ──┤ NGINX Ingress Controller  ├──►│ frontend x2                                  │
          (kind,    │ x2, TLS, rate limit       │   │ api x3-8 (HPA) ──► db (PostgreSQL) ──► PVC   │
       127.0.0.1)   └───────────────────────────┘   │   │ models (sola lettura)   ▲                │
                                                    │ polling-agent x2 ───────────┤                │
                                                    │ CronJob: retrain, db-backup, cleanup-tokens  │
                                                    └──────────────────────────────────────────────┘
```

| Architettura logica (report, sez. 8) | Realizzazione |
|---|---|
| Firewall esterni | porte 80/443 del cluster, NetworkPolicy del namespace `nginx-ingress` |
| Load balancer attivo-attivo | 2 repliche di NGINX Ingress Controller su nodi diversi |
| Firewall interni | NetworkPolicy `default-deny` in `secure-cloud`, aperti solo i flussi necessari |
| Automated scaling listener | HorizontalPodAutoscaler `api` (3-8 repliche, CPU 70%) + metrics-server |
| Istanze del servizio | Deployment `api`, stateless, una replica per pod |
| Polling agent attivo-passivo | Deployment `polling-agent` x2, lock su `log_db` (`backend/app/jobs/poll.py`) |
| Failover system | control plane di Kubernetes: probe, ReplicaSet, PodDisruptionBudget, sostituzione dei pod di un nodo guasto dopo 30 s |
| Disaster recovery storage | CronJob `db-backup` ogni 30 minuti su un volume di un altro nodo |
| Retraining | CronJob `retrain`: ogni 5 minuti esegue il job messo in coda dall'amministratore |

| Cartella / file | Contenuto |
|---|---|
| `kind-cluster.yaml` | cluster locale: 1 control plane + 2 worker |
| `network-policy-engine/`, `ingress-controller/`, `metrics-server/` | componenti di cluster |
| `app/` | l'applicazione; `app/active-model.env` è il modello attivo |
| `bootstrap/` | Job: utenti e database, migrazioni, modello v1 |
| `restore-job.yaml` | ripristino dal backup (solo in emergenza) |
| `loadtest/` | test di carico con `wrk` |
| `make_secrets.py` | genera i Secret da `secrets/`, usato da `scripts/k8s-up.ps1` |

## Avvio

Servono Docker Desktop (almeno 6 GB di memoria), `kubectl` (incluso in Docker Desktop) e kind
(`winget install Kubernetes.kind`). Le porte 80 e 443 dell'host devono essere libere. Dalla radice del repository:

```powershell
docker buildx bake -f docker-bake.hcl --load
```

```powershell
.\scripts\k8s-up.ps1
```

Lo script crea il cluster, carica le immagini, crea i Secret, installa tutto e verifica che le NetworkPolicy blocchino
davvero il traffico. Si può rilanciare: aggiorna ciò che è cambiato e conserva i dati. Usa `secrets/backend.env` e
`secrets/pg_superuser.txt` di WP2 se ci sono, altrimenti li genera. Il database del cluster è nuovo: quello di Compose
non viene toccato.

Primo amministratore (stampa una password temporanea, da cambiare al primo accesso):

```powershell
kubectl --context kind-secure-cloud -n secure-cloud exec deploy/api -- python scripts/create_admin.py --username admin --display-name "Amministratore" --temporary
```

Il servizio è su <https://secure-cloud.localhost>. Il certificato è autofirmato (`secrets/tls.crt`): il browser mostra un
avviso. Con un dominio vero si sostituiscono `secrets/tls.crt` e `secrets/tls.key` e il campo `host` in `app/ingress.yaml`.

I comandi seguenti usano il cluster e il namespace predefiniti:

```powershell
kubectl config use-context kind-secure-cloud; kubectl config set-context --current --namespace secure-cloud
```

## Operazioni

**Stato**: `kubectl get pods,hpa,cronjob -o wide`; log JSON: `kubectl logs -l app=api -f`.

**Nuova versione dell'applicazione**: build con un nuovo tag (`$env:TAG="0.1.1"`), stesso tag in
`app/kustomization.yaml` e `bootstrap/kustomization.yaml`, poi `.\scripts\k8s-up.ps1`. Con lo stesso tag i pod non
vengono riavviati.

**Retraining**: l'amministratore lo chiede dal pannello; parte entro 5 minuti. Per non aspettare:

```powershell
kubectl create job --from=cronjob/retrain retrain-now
```

**Promozione di un modello** (dopo l'approvazione nel pannello): scrivere `MODEL_VERSION` e `MODEL_SHA256` in
`app/active-model.env`, poi

```powershell
kubectl apply -k k8s/app; kubectl rollout status deployment/api
```

I pod vengono sostituiti uno alla volta. Con un hash sbagliato il primo pod nuovo non parte, l'aggiornamento si ferma e
quelli vecchi continuano a rispondere.

**Rollback**: riportare i valori precedenti nel file e riapplicare. In emergenza `kubectl rollout undo deployment/api`,
allineando poi il file: il successivo `apply` usa quello.

**SLA** (disponibilità lun-ven 8-18, numero e durata delle interruzioni):

```powershell
kubectl exec deploy/polling-agent -- python scripts/sla_report.py --days 7
```

**Ripristino dal backup.** Sostituisce `credentials_db` e `patients_db` con l'ultimo dump: quanto scritto dopo il dump
(al massimo 30 minuti) va perso.

```powershell
kubectl apply -f k8s/restore-job.yaml; kubectl logs -f job/db-restore
```

**Rotazione delle chiavi**: come nel [`RUNBOOK`](../backend/docs/RUNBOOK.md) §8, modificando `secrets/backend.env`; poi
`.\scripts\k8s-up.ps1` e `kubectl rollout restart deployment/api deployment/polling-agent` (i Secret non hanno l'hash
nel nome, quindi il riavvio va chiesto).

**Eliminazione del cluster**: `kind delete cluster --name secure-cloud`. Cancella **anche database e backup**; i modelli
restano in `.k8s-data/models`.

## Test di carico

```powershell
.\scripts\k8s-loadtest.ps1
```

```powershell
.\scripts\k8s-loadtest.ps1 -Rpm 0 -Connections 50 -Duration 60s
```

Il primo invia predizioni al ritmo di picco dello SLA (5.000 al minuto per 5 minuti), il secondo senza pause.
`kubectl get hpa -w` in un altro terminale mostra lo scaling.

Risultati del 15/12/2026. Ambiente di prova Linux con 28 CPU e 15 GB, **non** il PC del team: per la relazione vanno
rifatti sulla macchina di riferimento.

| Prova | Risultato |
|---|---|
| Picco SLA, 5 minuti, 100 connessioni | 28.313 richieste (5.661/min), tutte 201; p50 17 ms, p95 121 ms, p99 295 ms, max 1,34 s |
| Scaling durante la prova | da 3 a 8 repliche in circa 45 s |
| Senza pause, 1 minuto, 50 connessioni | 434.000 richieste: 12.100 servite, le altre fermate da NGINX con 429; nessun 5xx |
| Promozione, rollback e hash errato sotto traffico | circa 1.200 richieste, nessuna fallita |
| Riavvio del pod del database | di nuovo pronto in 4 s |
| Guasto di un worker (senza database) | per circa 50 s fallisce metà delle richieste, poi servizio pieno |
| Perdita dei dati e ripristino dal dump | pazienti, valutazioni e account recuperati |

- I `read` fra i *socket errors* di `wrk` sono connessioni inattive chiuse da NGINX quando ricarica l'elenco delle
  repliche, non richieste perse. Dopo ognuna `wrk` apre un secondo timer: per questo il ritmo può superare quello chiesto.
- Nel guasto di un nodo l'attesa è il tempo con cui Kubernetes lo dichiara `NotReady` (circa 40-50 s).

## Limiti noti

- **Database singolo**: se si ferma il pod riparte in pochi secondi, ma se si perde il suo nodo il servizio resta fermo
  finché il nodo non torna o non si ripristina il backup altrove. È l'unico punto di guasto singolo rimasto nel piano
  dati rispetto all'architettura logica. Il passo successivo è PostgreSQL replicato (operatore CloudNativePG o
  servizio gestito).
- **Control plane singolo**, come previsto dal WP3: se si ferma, i pod continuano a servire ma senza scaling né failover.
- **Cluster locale**: i "nodi" sono container dello stesso PC, quindi anche il volume di backup è sulla stessa macchina.
- **Metriche delle risorse**: CPU e memoria sono in metrics-server, usate dall'HPA ma non storicizzate in `log_db`.
- **Indirizzo dei client**: con il port mapping di kind tutti i client hanno lo stesso indirizzo e condividono il
  rate limit. Su un cluster reale: Service `LoadBalancer` con `externalTrafficPolicy: Local`.

## Su un cluster reale

Cambiano: `kind-cluster.yaml` (non serve), il Service di `ingress-controller/controller.yaml` (`LoadBalancer`),
`app/storage.yaml` (StorageClass ReadWriteMany), il nome delle immagini con il registry (`images:` nei
`kustomization.yaml`), `FORWARDED_ALLOW_IPS` (rete dei pod), certificato e dominio. `network-policy-engine/` non serve
se il CNI applica già le NetworkPolicy.

## Problemi frequenti

| Sintomo | Causa probabile |
|---|---|
| `kind create cluster`: porta 80 o 443 occupata | un altro server web sull'host (IIS, Compose): fermarlo o cambiare `hostPort` in `kind-cluster.yaml` |
| `the NetworkPolicies are not enforced` | il kernel non ha i moduli usati da kube-router: `kubectl -n kube-system logs ds/kube-router`. Su Docker Desktop aggiornare WSL (`wsl --update`) |
| `docker save … failed` | immagini non costruite con il tag di `app/kustomization.yaml` |
| pod `api` in `CrashLoopBackOff` | `kubectl logs` del pod: di solito `MODEL_SHA256` non corrisponde al file |
| Job `retrain` in errore al primissimo avvio | è partito prima del bootstrap: si può ignorare |
| HPA con CPU `<unknown>` | metrics-server si sta avviando (circa un minuto) |
