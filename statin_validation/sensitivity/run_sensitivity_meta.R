args <- commandArgs(trailingOnly = TRUE)
repo <- normalizePath(ifelse(length(args) >= 1, args[1], "."), winslash = "/", mustWork = TRUE)
out <- ifelse(length(args) >= 2, args[2], file.path(repo, "outputs", "statin_sensitivity"))
dir.create(out, recursive = TRUE, showWarnings = FALSE)
source(file.path(repo, "statin_validation", "meta_analysis", "common.R"))

files <- c(OAE = "oae.csv", SAE = "sae.csv", OAE_SAE = "oae_sae_combined.csv")
for (analysis in names(files)) {
  dat <- read.csv(file.path(repo, "statin_validation", "meta_analysis", "inputs", files[[analysis]]), stringsAsFactors = FALSE)
  proxy <- ifelse(analysis == "OAE_SAE", "max_component", "max_pt")
  dat <- dat[dat$proxy == proxy, , drop = FALSE]
  results <- analyse_outcomes(dat, random_effects = TRUE)
  write.csv(results, file.path(out, paste0(tolower(analysis), "_", proxy, "_random_effects.csv")), row.names = FALSE)
}
