# CTG Safety

**An arm-level resource for meta-analysis-ready safety evidence from ClinicalTrials.gov**

## Overview

CTG Safety is a relational, arm-level resource developed to organize and analyse adverse-event (AE) evidence reported in clinical trials registered on ClinicalTrials.gov.

Version 0.1.1 is based on the ClinicalTrials.gov XML snapshot downloaded on 24 March 2024. It integrates study characteristics, protocol and results arms, intervention information, AE records, terminology mappings, structured intervention regimens, rule-based arm pairs and outcome-specific safety comparisons.

The complete SQLite database and corresponding CSV exports are distributed separately through Figshare. This repository provides the source code, configuration examples, LLM prompts, validation utilities and analysis scripts used to construct, assess and apply CTG Safety.

**Dataset:** [CTG Safety v0.1.1 on Figshare](https://doi.org/10.6084/m9.figshare.33191478.v1)

## Dataset overview

| Component | Records |
|---|---:|
| Studies | 62,772 |
| Results arms | 154,054 |
| AE tables | 125,544 |
| AE-term records | 2,878,099 |
| Distinct original AE terms | 159,094 |
| Arm-level AE count records | 9,327,417 |
| Generated arm pairs | 29,718 |
| Arm-pair/outcome comparisons | 1,922,586 |
| Comparisons with estimable risk ratios | 987,868 |
| Double-zero comparisons | 934,718 |
| Relational database tables | 20 |
| Database fields | 252 |

The corresponding CSV exports contain 16,322,021 rows in total.

## Repository structure

- `src/`: Source code for XML extraction, results-arm linkage, terminology standardization, LLM-assisted intervention regimen structuring, arm-pair generation, safety comparisons and quality control.
- `prompts/`: Prompts and output schemas for structured intervention-regimen extraction.
- `config/`: Example configuration files with placeholders for local data resources.
- `examples/`: A small, licence-free example demonstrating the processing workflow.
- `validation/`: Validation summary scripts and reusable review and adjudication utilities. Only aggregate validation results are distributed.
- `statin_validation/`: Trial screening records, prepared analysis inputs and scripts for the statin safety meta-analysis.

## Installation

The Python workflows use Python 3.12.

```bash
python -m pip install -r requirements.txt
```

The statin meta-analysis uses R 4.5.1 and the `meta` package (version 8.5-0). See `environment.yml` and `statin_validation/R-packages.txt` for the environment specifications.

## Running the example

A small example is provided to demonstrate XML parsing, results-arm interpretation, intervention–placebo pairing, risk estimation and safety-claim generation.

Run from the repository root:

```bash
python -m examples.small_example.run_example
```

The example uses a reduced public ClinicalTrials.gov XML record and does not require licensed terminology resources or API credentials.

## Record-level validation

Five components were evaluated using 700 sampled validation units. Two independent AI reviewers assessed the sampled units, followed by manual review and adjudication of all units.

| Validation component | Accepted / assessed |
|---|---:|
| XML extraction | 100/100 |
| Results-arm linkage | 77/100 |
| Terminology standardization | 248/300 |
| LLM-structured intervention representation | 93/100 |
| Arm-pair generation (rule compliance) | 100/100 |

Terminology validation was stratified by vocabulary and mapping state: strict mapping, 89/90; semantic enhancement, 98/120; and unmapped decisions, 61/90. The combined 248/300 proportion is descriptive of the stratified validation sample and is not an estimate of database-wide terminology accuracy.

The 100% arm-pair result represents compliance with the predefined pair-generation rules, not confirmation of direct randomization or clinical comparability. A separate manual assessment identified no apparent comparability concerns in 43 pairs, potential concerns in 52 pairs and insufficient information in five pairs.

Detailed validation methods and results are reported in the associated Data Descriptor and Supplementary Information. Individual validation records, reviewer outputs and manual adjudication worksheets are not publicly redistributed.

## Rare-event sensitivity analysis (Supplementary Table S2)

[`rare_event_sensitivity.py`](src/safety_claims/rare_event_sensitivity.py) uses the public CTG Safety v0.1.1 SQLite database to compare whether the log-Wald and uncorrected Koopman 95% RR confidence intervals include 1. Supplementary Table S7 reports the random-effects sensitivity analysis. Supplementary Table S8 reports the sensitivity analysis using alternative outcome-construction rules.

Run from the repository root, substituting your local path to the downloaded SQLite file:

```bash
python -m src.safety_claims.rare_event_sensitivity path/to/ctg_safety_v0.1.1.sqlite
```

## Statin safety meta-analysis

The repository includes prepared analysis inputs and scripts for a utility assessment involving 69 trials, 144 results arms and 66 reference safety outcomes from the published Cholesterol Treatment Trialists' (CTT) analysis.

The primary analysis uses serious adverse events (SAEs), with other adverse events (OAEs) analysed as a complementary assessment and combined OAE+SAE results treated as exploratory.

The analysis includes:

- Mantel–Haenszel common-effect risk ratios and 95% confidence intervals;
- Continuity correction for studies with zero-event cells and exclusion of double-zero studies from risk-ratio estimation;
- Random-effects sensitivity analyses using REML estimation and Hartung–Knapp-adjusted confidence intervals;
- Alternative outcome-construction analyses;
- Benjamini–Hochberg adjustment for the primary SAE testing family, with Benjamini–Yekutieli adjustment as a sensitivity analysis;
- Outcome-level concordance assessment against the CTT reference analysis.

Run the primary analysis from the repository root:

```bash
Rscript statin_validation/meta_analysis/run_main_meta.R .
```

Additional commands and analysis inputs are documented in `statin_validation/README.md`.

## Reproducibility and licensing considerations

**ClinicalTrials.gov data.** The full XML snapshot is not included in this repository. Reconstructing the database requires the corresponding source records and local configuration.

**MedDRA.** MedDRA version 29.0 was used under an institutional licence. MedDRA source files, derived codes, term names, hierarchy information and mapping crosswalks are not redistributed. Reproducing MedDRA-based standardization requires a separately licensed installation.

**LLM-assisted processing.** Re-running intervention-regimen structuring requires access to the configured model endpoint and valid API credentials. Prompts and output schemas are provided, but model access and credentials are not included.

**Validation materials.** Aggregate validation results and general-purpose utilities are provided. Individual sampled records, AI reviewer outputs and manual adjudication materials are not publicly distributed.

The prepared statin meta-analysis inputs and scripts are provided for reproducing the reported analyses. Reconstructing the outcome mappings from original AE terms requires the corresponding locally licensed MedDRA resources and crosswalk.

## Licence

The code in this repository is released under the MIT License. The dataset is distributed separately under the licence specified in its Figshare record.

## Citation

Please cite the associated CTG Safety Data Descriptor and use the citation provided in the [CTG Safety v0.1.1 dataset record on Figshare](https://doi.org/10.6084/m9.figshare.33191478.v1).

**Dataset version:** 0.1.1

**Source snapshot:** ClinicalTrials.gov XML, 24 March 2024.
