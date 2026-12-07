# Statin utility validation

The final cohort comprises 69 trials and 144 results arms, benchmarked against
66 predefined safety outcomes in the Cholesterol Treatment Trialists’ (CTT)
analysis. The screening files retain the final arm selection and within-trial
pairing, plus the seven exclusions from the 76 reviewed candidates.

## Inputs and scope

- `screening/`: frozen included results arms, final pairing and excluded trials.
- `meta_analysis/inputs/`: prepared trial-by-outcome data for primary SAE,
  complementary OAE and exploratory combined OAE+SAE, including both the
  primary and alternative count proxies.
- `outcome_mapping/reference_outcomes.csv`: CTT outcome labels and published
  values. One has no published reference estimate. The empty crosswalk template
  documents input shape only; the licensed MedDRA mapping is not distributed.

Prepared files can reproduce the outcome-level models and concordance without
a MedDRA licence or registry download. Reconstructing the prepared counts from
individual trial AE terms requires the frozen registry data, a local MedDRA
29.0 licence and the matching locally held crosswalk. Absent registry rows
are not filled with zeros. Capped sums, particularly OAE+SAE, are proxy counts
and do not identify unique affected participants.

`outcome_mapping/build_capped_sum.py` is a generic arm-level aggregation
utility, not an end-to-end reconstruction of the frozen inputs (which also
requires trial-level arm pooling and combined-report proxy construction).

## Run from the repository root

Use R 4.5.1 and `meta` 8.5-0 (see `R-packages.txt` for the verified
`metafor` version as well):

```sh
Rscript statin_validation/meta_analysis/run_main_meta.R .
Rscript statin_validation/sensitivity/run_sensitivity_meta.R .
```

An optional second argument selects the output directory. By default the
runners write to `outputs/statin_main/` and `outputs/statin_sensitivity/`.

## Analysis and output

The primary capped-sum model is Mantel–Haenszel common-effect RR, with a 0.5
continuity correction for studies with zero cells (`method.incr = "only0"`).
Double-zero studies are excluded from RR estimation. Outcomes with one
estimable trial are shown separately and do not enter pooled testing.
For capped-sum inputs, the random-effects sensitivity uses REML and
Hartung–Knapp 95% CIs with the standard-error safeguard (`adhoc.hakn.ci = "se"`).
Failed random fits yield missing random estimates; the common-effect model
is retained when available. The alternative count construction changes only
the prepared proxy (max-PT for SAE and OAE; max-component for OAE+SAE), holding
the common-effect model fixed.

The main runner exports outcome results, coverage and CTT comparisons for all
three analyses. Significance concordance and Cohen's kappa use whether each
unadjusted 95% CI excludes 1. Directional agreement uses the same matched
pooled outcomes, except that CTT ratios reported as 1.00 are excluded for
direction only. Spearman correlation and the median absolute difference use
the natural log of both ratios and retain those reported as 1.00. Outcome
labels that do not match under the frozen name normalization are reported
separately in `*_reference_comparison.csv`. The generated
`*_reference_display.csv` files show the outcome-level comparisons presented
in Supplementary Table S6. Two known label variants are displayed beside their
corresponding reference outcomes and marked as name-unmatched. This display
does not affect the Table 3 denominators or FDR results.

BH adjustment and the BY sensitivity adjustment are restricted to valid
pooled SAE tests and are run separately for common- and random-effects P
values. OAE and OAE+SAE retain nominal P values; neither the unadjusted
concordance nor the 95% CIs are FDR-adjusted. The 119 common-effect and 117
random-effects valid tests across analyses are not a single FDR family.
