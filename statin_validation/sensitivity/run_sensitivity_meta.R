args <- commandArgs(trailingOnly = TRUE)
repo <- if (length(args)) args[[1]] else "."
if (!dir.exists(repo)) stop("Repository directory not found: ", repo)
out <- if (length(args) >= 2L) args[[2]] else file.path(repo, "outputs", "statin_sensitivity")
dir.create(out, recursive = TRUE, showWarnings = FALSE)
source(file.path(repo, "statin_validation", "meta_analysis", "common.R"))

for (analysis in names(analysis_files)) {
  proxy <- if (analysis == "OAE_SAE") "max_component" else "max_pt"
  alt <- read_analysis(repo, analysis, proxy)
  primary <- read_analysis(repo, analysis, "capped_sum")
  # Vary outcome construction under the same common-effect model (Table S8).
  alternatives <- analyse_outcomes(alt)
  comparison <- merge(analyse_outcomes(primary), alternatives, by = "endpoint",
                      all = TRUE, suffixes = c("_capped_sum", "_alternative"))
  comparison$alternative_proxy <- proxy
  write.csv(comparison, file.path(out, paste0(tolower(analysis), "_outcome_construction.csv")),
            row.names = FALSE)
  # Vary the model on unchanged capped-sum inputs (Table S7), with SAE FDR
  # applied separately to available common and random pooled p-values.
  rem <- adjust_primary_fdr(analyse_outcomes(primary, random_effects = TRUE), analysis)
  write.csv(rem, file.path(out, paste0(tolower(analysis), "_capped_sum_random_effects.csv")),
            row.names = FALSE)
}
