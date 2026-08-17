# CTG Safety

CTG Safety is a relational arm-level adverse-event dataset derived from the
ClinicalTrials.gov XML archive downloaded on 24 March 2024. The public release
links study design, protocol and results arms, interventions, adverse-event
terms and counts, structured regimens, terminology mappings, eligible arm
pairs, and safety claims in one SQLite database.

## Dataset

The CTG Safety v0.1.0 dataset and table-level CSV exports are available from
[Figshare](https://doi.org/10.6084/m9.figshare.33191478). This repository
contains construction, validation, and reproducibility code, not the full
2.7 GB database.

## Repository contents

- `src/extraction/`: ClinicalTrials.gov XML inventory and extraction.
- `src/arm_linkage/`: deterministic results-arm linkage.
- `src/regimen_structuring/`: LLM-assisted regimen import, checking, and RxNorm mapping.
- `src/terminology/`: strict MeSH/MedDRA/RxNorm mapping and semantic enhancement.
- `src/safety_claims/`: arm classification, within-study pairing, RR/CI/P values, and claims.
- `src/qc/`: database and release checks.
- `validation/`: record-level validation summaries and two-reviewer adjudication utilities.
- `statin_validation/`: 69-trial, 144-results-arm utility validation.
- `examples/small_example/`: a licence-free runnable record example.

## Installation

Python 3.12 dependencies can be installed with:

```bash
python -m pip install -r requirements.txt
```

The statin meta-analysis was run with R 4.5.1 and `meta` 8.5-0.

## Quick start

```bash
python -m examples.small_example.run_example
python -m validation.summarize_formal_validation
Rscript statin_validation/meta_analysis/run_main_meta.R .
```

## Construction workflow

`src/extraction/extract_registry.py` parses study design, protocol arms and
interventions, results arms, SAE/OAE tables, submitted event terms, and
arm-specific affected and at-risk counts. `src/arm_linkage/` links results arms
to protocol arms by normalized labels and single-arm structure. Strict
terminology mapping is followed by semantic enhancement for unresolved terms.
The build configuration is supplied through `config/example_config.json`; full
XML and terminology resources remain local.

## LLM-assisted regimen structuring

Results-arm descriptions were structured using an OpenAI-compatible chat
completions interface. The recorded model identifier was
`deepseek/deepseek-chat`, with temperature 0.1 and JSON-object output. The full
prompt and output schema are in `prompts/`. Reproduction requires an API key in
`LLM_API_KEY` (or `OPENAI_API_KEY`). No MedDRA material is sent to the model.

## Safety claims

Randomized parallel-group trials are screened for intervention and pure-placebo
results arms. Eligible within-study arm pairs are compared for shared AE terms.
The code calculates RR, log-Wald 95% CI, and a two-sided P value, applying 0.5
to all four cells when any cell is zero; double-zero comparisons are not
estimable. Direction labels are `higher_risk`, `lower_risk`, and
`no_clear_difference`.

## Technical validation

Formal validation covered XML extraction (100/100 acceptable), results-arm
linkage (82/100; all 64 stored links reviewed were correct), strict terminology
mapping (90/90), semantic enhancement (105/120), decisions to retain terms as
unmapped (63/90), and LLM-regimen usability (99/100). Two independent AI
reviewers were used before adjudication. The LLM endpoint assessed whether the
principal intervention or regimen remained identifiable and usable for
arm-level comparison, not whether every optional extracted field was correct.

## Statin utility validation

The strict screen yielded 72 trials; within-trial arm review produced 76
candidates, and the final eligibility review retained 69 trials and 144 results
arms. The utility analysis evaluates
OAE, SAE, and OAE+SAE capped-sum outcomes with Mantel–Haenszel common-effect RR
and compares the resulting conclusions with 66 published reference outcomes.
Max-PT/max-component and REML/Hartung–Knapp analyses are kept in the sensitivity
module.

## External resources and licences

ClinicalTrials.gov records are public source records. MeSH and RxNorm use their
respective source terms. MedDRA is licensed: this repository contains processing
code but no MedDRA files, names, codes, hierarchy dumps, crosswalks, or term-level
validation samples. Users must provide a locally licensed MedDRA installation.
Repository code is MIT licensed; the Figshare data release uses CC BY 4.0.

## Citation

Please cite the associated Data Descriptor and dataset DOI
`10.6084/m9.figshare.33191478`. Software citation metadata are provided in
`CITATION.cff`.
