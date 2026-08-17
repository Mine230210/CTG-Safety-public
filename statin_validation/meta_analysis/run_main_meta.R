args <- commandArgs(trailingOnly = TRUE)
repo <- normalizePath(ifelse(length(args) >= 1, args[1], "."), winslash = "/", mustWork = TRUE)
out <- ifelse(length(args) >= 2, args[2], file.path(repo, "outputs", "statin_main"))
dir.create(out, recursive = TRUE, showWarnings = FALSE)
source(file.path(repo, "statin_validation", "meta_analysis", "common.R"))
reference <- read_reference(file.path(repo, "statin_validation", "outcome_mapping", "reference_outcomes.csv"))

files <- c(OAE = "oae.csv", SAE = "sae.csv", OAE_SAE = "oae_sae_combined.csv")
summary_rows <- list()
for (analysis in names(files)) {
  dat <- read.csv(file.path(repo, "statin_validation", "meta_analysis", "inputs", files[[analysis]]), stringsAsFactors = FALSE)
  dat <- dat[dat$proxy == "capped_sum", , drop = FALSE]
  results <- analyse_outcomes(dat, random_effects = FALSE)
  comparison <- compare_reference(results, reference)
  write.csv(results, file.path(out, paste0(tolower(analysis), "_endpoint_results.csv")), row.names = FALSE)
  write.csv(comparison$endpoint, file.path(out, paste0(tolower(analysis), "_reference_comparison.csv")), row.names = FALSE)
  metrics <- comparison$metrics
  metrics$analysis <- analysis
  metrics$outcomes_represented <- length(unique(dat$endpoint))
  metrics$outcomes_pooled <- sum(results$status == "pooled_meta")
  summary_rows[[analysis]] <- metrics
}
summary <- do.call(rbind, summary_rows)
summary <- summary[, c("analysis", setdiff(names(summary), "analysis"))]
write.csv(summary, file.path(out, "summary.csv"), row.names = FALSE)
print(summary)
