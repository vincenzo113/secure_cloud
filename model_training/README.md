# SVM con task selection – DARWIN (P vs H)

Addestramento offline di un classificatore **SVM** (`sklearn.svm.SVC`) che distingue pazienti Alzheimer (P) da
soggetti sani (H) a partire dalle 25 task di scrittura del dataset DARWIN, con **task selection**. Il modello viene
esportato in `model.json` per la web app.

## Esecuzione

Dalla radice del repository (Python ≥ 3.10):

```powershell
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r model_training/requirements.txt
.\venv\Scripts\python.exe model_training/train_svm.py        # training + valutazione, ~1 minuto
.\venv\Scripts\python.exe model_training/predict.py          # test del modello salvato sul test set
```

Opzioni:
- `train_svm.py --data altro.csv` per un dataset in un altro percorso; `--no-nested` salta la nested CV.
- `predict.py --data nuovi_soggetti.csv --out previsioni.csv` predice un altro CSV con le stesse colonne.
  Se il CSV ha la colonna `class`, stampa anche le metriche.

Dipendenze: numpy, pandas, scikit-learn, matplotlib, seaborn (`requirements.txt`).

## File

| File | Contenuto |
|---|---|
| `config.py` | parametri: percorsi, 25 task × 18 feature, seed, split, CV, selezione top-k, griglia SVM |
| `data.py` | caricamento e controlli, `get_task_columns(task_id, ...)`, verifica delle 450 colonne, bilanciamento, split |
| `task_selection.py` | metriche di ogni task da sola, selezione top-k, nested CV |
| `svm_model.py` | `Pipeline(StandardScaler, SVC)`, `GridSearchCV` su `C` / `kernel` / `gamma`, rifit, calibrazione, export in `model.json`, `predict()` con sola NumPy |
| `evaluation.py` | metriche, intervallo di Wilson, report, grafici |
| `train_svm.py` | script di training |
| `predict.py` | inferenza di `model.json` su un CSV (default: test set), senza riaddestrare |

## Pipeline

1. **Dati**: controllo delle 450 colonne di feature (errore esplicito altrimenti). Task *t* = colonne
   `(t-1)*18 … t*18-1`, verificate anche con il suffisso numerico dei nomi (`air_time12` → task 12).
2. **Bilanciamento e split** (come WP1): undersampling di P (89 → 85, seed 42), poi split stratificato 70/30:
   development 118 (59 P + 59 H), test 52 (26 P + 26 H).
3. **Task selection** sul solo development: ogni task viene valutata da sola (SVM lineare `C=0.1`, CV a 5 fold);
   le task sono ordinate per ROC-AUC e si tengono le prime *k*, con *k* ∈ {3, 5, 8, 10, 12, 15, 20} scelto dalla
   ROC-AUC in CV ripetuta 3 × 5.
4. **Nested CV**: selezione e tuning ripetuti da zero dentro ogni fold esterno, per una stima non ottimistica.
5. **Tuning**: `GridSearchCV` dell'SVM sulle task selezionate (griglia di WP1: linear con C ∈ {0.01, 0.1, 1};
   rbf con C ∈ {0.1, 1, 10} e gamma ∈ {scale, 0.01}), poi rifit su tutto il development.
6. **Test**: una sola valutazione sui 52 soggetti del test set.

Scaler e SVM sono sempre nella stessa `Pipeline`: in ogni fold vengono fittati solo sul train del fold.

## Risultati

Task selezionate: **[23, 25, 17, 9, 15]** (90 feature); SVM rbf, `C=1`, `gamma=0.01`.

| | Accuracy | ROC-AUC |
|---|---|---|
| CV development (grid search) | 0.907 ± 0.063 | 0.970 |
| Nested CV (selezione + tuning) | 0.890 ± 0.036 | 0.951 |
| Test set (52 soggetti) | 0.731 (IC 95 % 0.60–0.83) | 0.808 |

## Output (`model_training/results/`)

| File | Contenuto |
|---|---|
| `train_svm.log` | log completo del training |
| `single_task_metrics.csv` | metriche di ogni task da sola (accuracy, precision, recall, F1, ROC-AUC) |
| `selected_tasks.csv` | task selezionate con ROC-AUC e colonne |
| `nested_cv.csv`, `grid_search_results.csv` | nested CV e tutte le configurazioni SVM provate |
| `holdout_metrics.csv` | metriche del modello finale sul test set |
| `model.json` | modello: scaler, parametri SVM, calibrazione, task / colonne selezionate, metriche, versioni |
| `undersampled_ids.csv`, `dev_set.csv`, `holdout_set.csv` | bilanciamento e split |
| `test_predictions.csv` | previsioni scritte da `predict.py` |
| `figures/*.png` | ROC-AUC per task, scelta di *k*, matrici di confusione |

## Differenze rispetto ai riferimenti

**Rispetto a WP1**
- *Task selection*: top-k per ROC-AUC invece della greedy forward. Con l'SVM la greedy si adattava troppo al
  development e sceglieva task diverse a ogni fold (nested CV 0.80 contro 0.89 del top-k). La scelta è stata
  fatta solo sul development, senza usare il test set.
- *Nested CV*: ripete anche la grid search dell'SVM, quindi stima l'intera procedura del modello finale.
- *Modello finale*: SVM invece della Logistic Regression; rimossi gli altri modelli e l'MLP.
- *Probabilità*: niente `SVC(probability=True)` (deprecato da scikit-learn 1.9). Esito = segno della decision
  function; confidenza = sigmoide di Platt fittata sui decision value out-of-fold del development. Metriche:
  classi da `predict`, ROC-AUC dalla decision function.
- *`model.json`*: intercetta + `coef` (kernel lineare) oppure support vector, `dual_coef` e `gamma` (rbf), più i due
  parametri di Platt.
- *Metriche*: aggiunte precision, recall e F1 in CV e la specificità sul test set.
- *Colonne → task*: per posizione (blocchi di 18) invece che dal suffisso del nome, che resta come controllo.

**Rispetto al notebook di stile**
- Moduli `.py` invece di un notebook unico, con configurazione separata.
- Split 70/30 bilanciato e `Pipeline` per fold (come WP1) invece di 80/20 con `ColumnTransformer`: tutte le
  feature DARWIN sono numeriche e vanno tutte scalate.
- `SVC(kernel='linear')` fisso sostituito dalla grid search di WP1.
- Output con `logging` (console + file) nello stesso formato (Accuracy ×100, Training Time, classification report,
  heatmap della confusion matrix); i grafici sono salvati in PNG.
