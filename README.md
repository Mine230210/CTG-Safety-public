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

## Reading the released data

### Terminology mapping and arm provenance

- For strict mappings, inspect `conditions.mapping_method` and `conditions.mapping_status` for MeSH, and `protocol_interventions.rxnorm_mapping_method` and `protocol_interventions.rxnorm_mapping_status` for RxNorm. Accepted similarity-based enhancements are recorded separately in `semantic_enhancement_mappings`. Use `terminology`, `source_table` and `source_key` to identify the source. For MeSH, `source_key` corresponds to `conditions.condition_norm`. For RxNorm, it corresponds to `rxnorm_cache.query_key`.
- For adverse-event terms, inspect `ae_terms.mapping_method` and `ae_terms.mapping_status`. The public release includes original registry terms and non-proprietary mapping fields. MedDRA concept codes, names, hierarchy and semantic-enhancement mappings remain in the licensed workflow. An `unmapped` status records that the applicable mapping step left the term unresolved.
- To trace intervention information, start from `results_arms.result_arm_id`. An `arm_links` record with `link_status = 'linked'` records an accepted protocol-arm link. Join `arm_interventions` on `result_arm_id` to trace the associated protocol interventions. `llm_arm_regimens` joins to the results arm by `result_arm_id`, and `llm_regimen_components` joins to the regimen by `llm_regimen_id`. The two sources can coexist and their presence alone does not establish agreement. The `intervention_llm_regimen_id` and `placebo_llm_regimen_id` fields in `arm_pairs` identify the structured regimen inputs used for each candidate pair.

### Trial-specific safety comparisons

Each `safety_claims` row represents one candidate intervention–placebo arm pair, one adverse-event entry and one event type. Start with the affected-participant counts and the at-risk denominators. An omitted adverse-event record is unavailable. A double-zero comparison has two reported zero affected counts and valid denominators. It retains the risk difference (RD) and its 95% confidence interval, with RR, RR interval, RR P value and direction label left null.

Risk ratio (RR) confidence intervals and two-sided P values use the log-Wald method. For RR-estimable comparisons with any zero cell, 0.5 is added to all four cells before RR estimation. RD uses the original counts and a Newcombe hybrid Wilson score interval. `p_value` is nominal and unadjusted for multiplicity in `safety_claims`. For RR-estimable comparisons, `higher_risk` and `lower_risk` require P < 0.05 and RR above and below 1, respectively. `no_clear_difference` summarizes the remaining estimable comparisons. These labels describe single comparisons and establish neither a confirmed safety signal nor equivalence. `claim_text` gives the reported counts, denominators and proportions in neutral wording. The pooled statin analysis applies a separate FDR procedure to the primary SAE family.

The registry AE observation window (`studies.ae_time_frame`) is study-level free text. Arm-specific exposure and person-time are unavailable for systematic exposure-adjusted incidence-rate estimation.

### Release files and integrity checks

The [Figshare release](https://doi.org/10.6084/m9.figshare.33191478.v1) includes the SQLite database, the ZIP archive of table-level CSVs, a README and `data_dictionary.csv`. The data dictionary lists the public fields and units. To check the downloaded SQLite database against the expected table and field counts and print its SHA-256 digest, run from the repository root:

```bash
python -m src.qc.verify_public_release path/to/ctg_safety_v0.1.1.sqlite --dictionary path/to/data_dictionary.csv --checksum
```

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

[`rare_event_sensitivity.py`](src/safety_claims/rare_event_sensitivity.py) uses the public CTG Safety v0.1.1 SQLite database to compare whether the log-Wald and uncorrected Koopman 95% RR confidence intervals include 1. Across 930,270 rare-event comparisons, the two methods agreed on this classification for 896,451 comparisons (96.36%). Supplementary Table S7 reports the random-effects sensitivity analysis. Supplementary Table S8 reports the sensitivity analysis using alternative outcome-construction rules.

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

## Source versions and maintenance

| Resource | Version or access date used for v0.1.1 |
|---|---|
| ClinicalTrials.gov | Frozen XML archive downloaded on 24 March 2024. |
| MeSH | 2026 descriptor XML release. NLM [announced its availability](https://www.nlm.nih.gov/pubs/techbull/jf26/brief/jf26_MeSH_RDF_2026_DSrelease.html) on 14 January 2026. |
| RxNorm | Version `06-Jul-2026` [released on 6 July 2026](https://www.nlm.nih.gov/research/umls/licensedcontent/rxnormfiles.html), with RxNav queries on 21 and 23 July 2026. |
| MedDRA | English v29.0, released on 1 March 2026 and used under an institutional licence. |

The dates for MeSH and MedDRA are release dates. Their local acquisition dates were not recorded. Terminology standardization annotated the frozen source records.

We plan to publish updates as distinct dataset versions and retain earlier releases for citation and reproducibility. Each update will document the registry snapshot date, terminology versions and material processing changes, and undergo quality-control checks before release. Updates will be made when source changes warrant a new release.

## Licence

The code in this repository is released under the MIT License. The dataset is distributed separately under the licence specified in its Figshare record.

## Citation

Please cite the associated CTG Safety Data Descriptor and use the citation provided in the [CTG Safety v0.1.1 dataset record on Figshare](https://doi.org/10.6084/m9.figshare.33191478.v1).

**Dataset version:** 0.1.1

**Source snapshot:** ClinicalTrials.gov XML, 24 March 2024.
