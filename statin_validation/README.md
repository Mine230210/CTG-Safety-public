# Statin utility validation

This analysis asks whether CTG Safety can support a real randomized-trial safety
meta-analysis. The strict automatic screen identified 72 trials. Review of the
complete within-trial arm structure removed three invalid contrasts and restored
seven clean contrasts missed by the component rule, yielding 76 candidates. A
subsequent eligibility review excluded seven trials with unsuitable
co-interventions or treatment contexts, leaving 69 trials and 144 results arms.

`screening/` contains the automatic screen, review exclusions, and final arm
selection. `outcome_mapping/` contains the 66 reference outcomes and code for
loading a locally licensed AE-term crosswalk. The crosswalk itself is not
redistributed. `meta_analysis/` runs the prespecified capped-sum OAE, SAE, and
OAE+SAE analyses. `sensitivity/` runs the max-PT/max-component definitions with
REML random effects and Hartung–Knapp intervals.

Run the main analysis from the repository root:

```bash
Rscript statin_validation/meta_analysis/run_main_meta.R .
```

The script uses risk ratios, Mantel–Haenszel common-effect pooling, a 0.5
correction for one-zero studies, exclusion of double-zero studies, and a
minimum of two trials for pooling. Outputs are written under `outputs/`.
