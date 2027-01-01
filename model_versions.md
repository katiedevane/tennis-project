# Model versions: wta_match_model

Served version: **1** (since 20270101T165157Z). Updated by notebook 19 (code-v12).

## Versions
| version | status | training seasons | training rows | data release | test 2025 log loss | test 2025 accuracy | MLflow run |
|---|---|---|---|---|---|---|---|
| 1 | champion (served) | 2016-2024 | 20370 | v2 | 0.6274 | 0.642 | 898afb18022a |
| 2 | challenger (not promoted) | 2013-2024 | 27684 | v3 | 0.6277 | 0.6424 | 277d9831e985 |

## Retraining experiment (20270101T165136Z)
Extending the training data from 2016-2024 to 2013-2024 had no significant effect on test log loss (+0.0004, 95% CI -0.0009 to +0.0017). Version 1 stays champion; version 2 stays a challenger.

Test set unchanged since milestone 3: release v2 split=test (2025), 2,472 matches.

## Pointer history (champion.json)
| utc | from | to | reason |
|---|---|---|---|
| 20270101T152722Z | - | 1 | initial champion: selected and tested in notebook 17 |
| 20270101T155709Z | 1 | 2 | drill step 1: promote challenger |
| 20270101T155810Z | 2 | 1 | drill step 2: roll back |
| 20270101T155912Z | 1 | 1 | decision: keep v1 (v2 not significantly better on test 2025) |
| 20270101T163202Z | 1 | 2 | drill: promote challenger v2 |
| 20270101T163207Z | 2 | 1 | drill: roll back to v1 |
| 20270101T163211Z | 1 | 1 | decision: keep v1 (v2 not significantly better on test 2025) |
| 20270101T165146Z | 1 | 2 | drill: promote challenger v2 |
| 20270101T165151Z | 2 | 1 | drill: roll back to v1 |
| 20270101T165157Z | 1 | 1 | decision: keep v1 (v2 not significantly better on test 2025) |

Rollback: `ml.set_champion(bucket, <previous version>, "<reason>", client, MODEL_NAME)`; every service worker serves it within POLL_SECONDS.
