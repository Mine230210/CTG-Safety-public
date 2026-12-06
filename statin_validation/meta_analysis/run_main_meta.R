args <- commandArgs(trailingOnly = TRUE)
repo <- if (length(args)) args[[1]] else "."
if (!dir.exists(repo)) stop("Repository directory not found: ", repo)
out <- if (length(args) >= 2L) args[[2]] else file.path(repo, "outputs", "statin_main")
dir.create(out, recursive = TRUE, showWarnings = FALSE)
source(file.path(repo, "statin_validation", "meta_analysis", "common.R"))
reference <- read_reference(file.path(repo, "statin_validation", "outcome_mapping", "reference_outcomes.csv"))

summary_rows <- fdr_rows <- list()
for (analysis in names(analysis_files)) {
  dat <- read_analysis(repo, analysis, "capped_sum")
  # Fit the REML/HK sensitivity on the same capped-sum data. Neither the
  # random-effects model nor its FDR family substitutes for the main MH result.
  results <- adjust_primary_fdr(analyse_outcomes(dat, random_effects = TRUE), analysis)
  comparison <- compare_reference(results, reference)
  stem <- tolower(analysis)
  write.csv(results, file.path(out, paste0(stem, "_endpoint_results.csv")), row.names = FALSE)
  write.csv(comparison$endpoint, file.path(out, paste0(stem, "_reference_comparison.csv")), row.names = FALSE)
  display <- reference_display(comparison$endpoint)
  write.csv(display, file.path(out, paste0(stem, "_reference_display.csv")), row.names = FALSE)
  metrics <- comparison$metrics
  metrics$analysis <- analysis
  metrics$contributing_trials <- length(unique(dat$nct_id))
  metrics$reference_outcomes <- nrow(reference)
  # Prepared endpoints are defined by the CTT crosswalk. Name harmonization
  # for concordance is a separate operation and must not redefine coverage.
  metrics$outcomes_represented <- nrow(results)
  metrics$outcomes_pooled <- sum(results$status == "pooled_meta")
  metrics$outcomes_single_trial <- sum(results$status == "single_trial")
  metrics$outcomes_not_estimable <- sum(startsWith(results$status, "not_estimable"))
  metrics$outcomes_common_fit_failed <- sum(results$status == "meta_error")
  metrics$outcomes_random_fit_failed <- sum(results$random_fit_status %in% c("failed_common_only", "failed", "invalid_estimate"))
  summary_rows[[analysis]] <- metrics
  fdr_rows[[analysis]] <- fdr_summary(results, analysis)
}
summary <- do.call(rbind, summary_rows)
summary <- summary[, c("analysis", setdiff(names(summary), "analysis"))]
write.csv(summary, file.path(out, "summary.csv"), row.names = FALSE)
write.csv(do.call(rbind, fdr_rows), file.path(out, "fdr_summary.csv"), row.names = FALSE)
writeLines(c(R.version.string, paste("meta", getNamespaceVersion("meta")),
             paste("metafor", getNamespaceVersion("metafor"))),
           file.path(out, "software_versions.txt"))
print(summary)
