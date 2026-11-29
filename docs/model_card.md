# Model card: wta_match_model v1

| Field | Value |
|---|---|
| Model | wta_match_model, MLflow registry version 1 (champion) |
| Task | Probability that player A wins a WTA main-draw singles match (player A/B assignment is random) |
| Architecture | Logistic regression (elastic-net penalty, l1_ratio 0 = L2) (scikit-learn 1.6.1); settings {"C": 0.1, "l1_ratio": 0.5} |
| Inputs | 22 pre-match features -> 33 model columns (rank ratio, form, surface form, experience, head-to-head, entry flags, weather, elevation, surface, level, round) |
| Training data | Model-data release v2 (manifest sha256 dd9faad90f29): tuned on train 2016-22 with rolling season folds, compared on dev 2023-24, refitted on train + dev (20,370 matches) |
| Selection metric | Log loss (cross-entropy); also Brier score, accuracy, AUC |
| Test 2025 | log loss 0.627 (95% CI 0.608-0.647), accuracy 64.2% (62.3%-66.1%), Brier 0.219, AUC 0.702; n = 2,472 matches, 52 tournaments |
| Baseline on test | Better-ranked player wins: accuracy 62.1%; rank-only logistic regression: log loss 0.638. Difference vs rank-only: -0.0108 (95% CI -0.0168 to -0.0054) |
| Holdout 2026 (drift check) | log loss 0.611 (95% CI 0.594-0.633), accuracy 64.0% (61.3%-66.6%), Brier 0.213, AUC 0.719; n = 1,239 matches, 24 tournaments |
| Intended use | Academic project on match prediction (MSc module) |
| Not intended for | Betting, or judging individual players |
| Version | Code code-v11 (commit 2d4d088a), data release v2, MLflow run 898afb18022a4a3193205b158dbecdb8 |

## Evaluation
- Dev 2023-24 (fitted on train): log loss 0.624 (95% CI 0.613-0.635), accuracy 65.1% (63.8%-66.4%), Brier 0.218, AUC 0.704; n = 4,895 matches, 109 tournaments.
- Intervals: accuracy by Wilson; log loss by resampling whole tournaments (2000 resamples).
- Calibration on dev: figure 17_calibration.

## Where it performs worse (dev)
- Weakest subgroups: round = SF: accuracy 57.3% (50.6%-63.7%, n=213); rank gap = <1.5x: accuracy 59.2% (56.3%-62.0%, n=1,133); rank gap = 1.5-3x: accuracy 60.1% (57.8%-62.5%, n=1,673).
- Confident predictions (one player at least 75%): accuracy 81.8% (79.1%-84.3%, n=848).
- Matches ending in a retirement: accuracy 54.5% (46.7%-62.2%, n=154); other matches 65.5% (64.1%-66.8%, n=4,741).
- Matches with a newcomer (fewer than 10 earlier matches): accuracy 71.1% (67.6%-74.5%, n=655).

## Limitations and risks
- Rankings and form lag behind sudden changes (injury returns, breakthroughs).
- No information on injury, fatigue or scheduling; retirements are effectively unpredictable.
- Weather is a daytime average over the possible match days, not the conditions at the hour of play.
- Data from one public source (Sackmann WTA archive); errors there carry through. Covers WTA main draws only.
- Player heights were left out because their missingness changes over time (see feature spec).

## Ethical considerations
- Publicly available data about named professional players; no sensitive personal data is used.
