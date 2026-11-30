# SVM con task selection – DARWIN (P vs H)

Addestramento offline di un classificatore **SVM** (`sklearn.svm.SVC`) che distingue pazienti Alzheimer (P) da
soggetti sani (H), con **task selection** greedy forward. La logica replica `context/WP1_model_training.ipynb`; lo
stile (sezioni, commenti `GOAL` / `EXPLANATION`, report di output) segue
`context/alzheimer-supervised-ml-classification-eda.ipynb`, limitatamente a gestione dati e SVM.

## Esecuzione

```powershell
pip install -r model_training/requirements.txt
python model_training/train_svm.py                 # usa dataset/data.csv
python model_training/train_svm.py --data altro.csv --no-nested   # percorso diverso, senza nested CV
```

### Test del modello salvato (senza riaddestrare)

```powershell
python model_training/predict.py                          # hold-out: results/holdout_set.csv
python model_training/predict.py --data nuovi_soggetti.csv --out previsioni.csv
```

`predict.py` (funzione `run_inference_on_testset()`) carica `results/model.json`, predice con la sola NumPy e,
se il CSV contiene la colonna `class`, stampa Accuracy, classification report, metriche di WP1 con IC 95 %, salva
`figures/confusion_matrix_test.png` e controlla che l'accuracy coincida con quella salvata al training. Le previsioni
(classe, confidenza, probabilità di P, decision value) vanno in `results/test_predictions.csv`. Richiede di aver
eseguito prima `train_svm.py`. Non usare come test il dataset completo: contiene i soggetti di training.

Python ≥ 3.10. Tempo su un portatile: ~1 minuto (di cui ~35 s di nested CV).

## File

| File | Contenuto |
|---|---|
| `config.py` | tutti i parametri: percorsi, 25 task × 18 feature, seed, split, CV, `MIN_GAIN`, `PATIENCE`, modello di selezione, griglia SVM |
| `data.py` | caricamento e controlli, `get_task_columns(task_id, ...)`, verifica delle 450 colonne, bilanciamento, split development / hold-out |
| `task_selection.py` | score di ogni task da solo, greedy forward di WP1 (diagnostica), selezione finale con la strategia configurata, ridondanza, nested CV, tabella "perché scelto / escluso" |
| `selection_strategies.py` | strategie di task selection alternative + confronto in nested CV ripetuta |
| `compare_selection.py` | script del confronto tra strategie (solo development set) → `results/selection_comparison.csv` |
| `predict.py` | inferenza di `model.json` sul test set, senza riaddestrare |
| `svm_model.py` | `Pipeline(StandardScaler, SVC)`, `GridSearchCV` su `C` / `kernel` / `gamma`, rifit, calibrazione di Platt, export in `model.json`, `predict()` con sola NumPy |
| `evaluation.py` | metriche, intervallo di Wilson, report in stile notebook, grafici |
| `train_svm.py` | script principale; sezioni numerate come in WP1 |

## Output (`model_training/results/`)

| File | Contenuto |
|---|---|
| `train_svm.log` | log completo dell'esecuzione (uguale a quanto stampato a console) |
| `single_task_metrics.csv` | **metriche per task** (accuracy, precision, recall, F1, ROC-AUC, std; CV a 5 fold, ogni task da solo) |
| `selected_tasks.csv` | **task selezionate** in ordine di ingresso, con le loro colonne |
| `greedy_path.csv`, `greedy_candidates.csv` | percorso greedy completo e score di ogni candidato a ogni passo |
| `task_redundancy.csv`, `task_stability.csv`, `nested_cv.csv`, `task_selection_explain.csv` | ridondanza, stabilità, nested CV, motivazione di ogni scelta |
| `cv_all_vs_selected.csv` | CV: tutti i 25 task vs task selezionati (non-nested e nested) |
| `grid_search_results.csv` | tutte le configurazioni SVM con le metriche CV |
| `holdout_metrics.csv`, `performance_comparison.csv`, `holdout_predictions.csv` | **metriche del modello finale** sull'hold-out e confronto con l'SVM su tutti i 25 task |
| `model.json` | modello v1: scaler, parametri SVM, sigmoide di Platt, task / colonne selezionate, metriche, versioni |
| `undersampled_ids.csv`, `dev_set.csv`, `holdout_set.csv` | bilanciamento e split (come WP1) |
| `figures/*.png` | score per task, percorso greedy, ridondanza, stabilità, matrici di confusione, confronto F1 |

## Pipeline in breve

1. Controllo delle 450 colonne di feature (errore esplicito altrimenti); task *t* = colonne `(t-1)*18 … t*18-1`,
   verificate anche con il suffisso numerico dei nomi (`air_time12` → task 12).
2. Undersampling di P (89 → 85, seed 42) prima dello split; development 118 (59 + 59) / hold-out 52 (26 + 26).
3. `StratifiedKFold(5, shuffle=True, random_state=42)` sul development, unico per selezione, tuning e confronto.
4. Task selection a livello di task con `SELECTION_STRATEGY = "topk_auc"`: task ordinati per ROC-AUC da soli,
   si tengono i primi *k*, con *k* ∈ {3, 5, 8, 10, 12, 15, 20} scelto dalla ROC-AUC in CV ripetuta 3×5.
   La greedy forward di WP1 viene calcolata comunque come diagnostica (`greedy_path.csv` / `.png`).
5. Nested CV: selezione + grid search SVM ripetute da zero dentro ogni fold esterno.
6. `GridSearchCV` dell'SVM sui task selezionati (griglia di WP1), rifit sul development, una sola valutazione sull'hold-out.

## Scelta della strategia di selezione

La greedy di WP1 con l'SVM si adattava troppo al development (CV 0.915, ma nested 0.796 e hold-out 0.692). Le
strategie sono state confrontate con `compare_selection.py`: nested CV ripetuta 2 × 5 fold **sul solo development
set**, con selezione e tuning dell'SVM rifatti dentro ogni fold esterno. L'hold-out non è stato usato per la scelta.

| Strategia | Accuracy nested | ± std | ROC-AUC | task medi |
|---|---|---|---|---|
| **topk_auc** (scelta) | **0.877** | 0.043 | 0.954 | 11.5 |
| tutte le 25 task (solo riferimento) | 0.872 | 0.079 | 0.935 | 25 |
| backward_auc | 0.847 | 0.075 | 0.906 | 7.7 |
| forward_auc_rep | 0.822 | 0.056 | 0.870 | 5.1 |
| forward_acc (WP1) | 0.822 | 0.075 | 0.901 | 5.4 |
| forward_auc | 0.776 | 0.098 | 0.869 | 4.7 |
| stability | 0.762 | 0.082 | 0.826 | 2.8 |

Risultato del modello finale (task [23, 25, 17, 9, 15], SVM rbf `C=1`, `gamma=0.01`):

| | Accuracy | ROC-AUC |
|---|---|---|
| CV development (grid search) | 0.907 ± 0.063 | 0.970 |
| Nested CV (selezione + tuning) | 0.890 ± 0.036 | — |
| Hold-out (52 soggetti, una volta) | 0.731 (IC 95 % 0.60–0.83) | 0.808 |
| Hold-out, greedy WP1 (versione precedente) | 0.692 | 0.753 |

Per tornare alla greedy di WP1: `SELECTION_STRATEGY = "forward_acc"` in `config.py`.

Scaler e SVM sono sempre nella stessa `Pipeline`: in ogni fold vengono fittati solo sul train del fold.

## Differenze rispetto ai riferimenti

**Rispetto a WP1**
- *Strategia di selezione*: la selezione finale è top-k per ROC-AUC invece della greedy forward, perché in nested
  CV ripetuta la greedy con l'SVM si adattava troppo al development (vedi sopra). La greedy di WP1 resta calcolata,
  ed è selezionabile da `config.py`.
- *Nested CV*: ripete anche la grid search dell'SVM dentro ogni fold esterno (WP1 usava il solo modello di
  selezione), quindi stima l'intera procedura del modello finale.
- *Modello di selezione*: SVM lineare `C=0.1` (la migliore configurazione SVM della grid di WP1) invece di
  LogReg `C=0.1`, per coerenza con il modello finale (WP1 motiva la sua scelta proprio con questa coerenza).
  Con `SEL_MODEL_NAME = "logreg"` in `config.py` si torna alla selezione di WP1, che viene riprodotta esattamente
  (task `[9, 23, 3, 14, 2]`).
- *Modello finale*: SVM (richiesta del progetto) invece della Logistic Regression; confronto con altri modelli
  e MLP PyTorch rimossi.
- *Probabilità*: niente `SVC(probability=True)` (deprecato da scikit-learn 1.9 e non sempre coerente con
  `predict`). Esito = segno della decision function; confidenza = sigmoide di Platt fittata sui decision value
  out-of-fold del development. Metriche: classi da `predict`, ROC-AUC dalla decision function (le stesse
  quantità usate da `GridSearchCV`), non soglia 0.5 sulla probabilità.
- *`model.json`*: contiene intercetta + `coef` (kernel lineare) oppure support vector, `dual_coef` e `gamma`
  (rbf), più i due parametri di Platt; la verifica NumPy controlla la decision function.
- *Metriche*: aggiunte precision, recall, F1 in CV (per task, greedy, grid, nested) e la specificità sull'hold-out.
- *Colonne → task*: per posizione (blocchi di 18), come richiesto, invece che dal suffisso del nome; il suffisso
  resta come controllo di coerenza.
- *Categorie dei task* (Memory / Graphic / Copy) non riportate.

**Rispetto al notebook di stile**
- Codice in moduli `.py` invece di un notebook unico (richiesta di codice modulare con configurazione separata).
- Nessuno split 80/20 fisso né `ColumnTransformer`: split 70/30 bilanciato e `Pipeline` per fold come in WP1
  (tutte le feature DARWIN sono numeriche e vanno tutte scalate).
- `SVC(kernel='linear')` fisso sostituito dalla grid search di WP1.
- Output con `logging` (console + file) invece di `print`, nello stesso formato
  (Accuracy ×100, Training Time, classification report, heatmap della confusion matrix, tabella F1 / Accuracy);
  i grafici sono salvati in PNG invece di essere mostrati.
