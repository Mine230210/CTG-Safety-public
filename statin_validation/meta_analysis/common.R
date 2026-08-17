suppressPackageStartupMessages(library(meta))

analyse_outcomes <- function(dat, random_effects = FALSE) {
  endpoints <- sort(unique(dat$endpoint))
  rows <- lapply(endpoints, function(endpoint_name) {
    x <- dat[dat$endpoint == endpoint_name & dat$n_e > 0 & dat$n_c > 0, , drop = FALSE]
    before <- length(unique(x$nct_id))
    double_zero <- x$event_e == 0 & x$event_c == 0
    x <- x[!double_zero, , drop = FALSE]
    after <- length(unique(x$nct_id))
    base <- data.frame(endpoint = endpoint_name, trials_available = before,
      trials_estimable = after, status = ifelse(after >= 2, "pooled_meta",
        ifelse(after == 1, "single_trial", "not_estimable")),
      rr_common = NA_real_, lower_common = NA_real_, upper_common = NA_real_,
      p_common = NA_real_, rr_random = NA_real_, lower_random = NA_real_,
      upper_random = NA_real_, p_random = NA_real_, I2 = NA_real_, Q = NA_real_,
      p_Q = NA_real_, tau2 = NA_real_, stringsAsFactors = FALSE)
    if (after == 0) return(base)
    fit <- metabin(event.e = event_e, n.e = n_e, event.c = event_c, n.c = n_c,
      studlab = nct_id, data = x, sm = "RR", method = "MH", common = TRUE,
      random = random_effects && after >= 2, method.tau = "REML",
      method.random.ci = "HK", adhoc.hakn.ci = "se", incr = 0.5,
      method.incr = "only0", allstudies = FALSE)
    base$rr_common <- exp(fit$TE.common)
    base$lower_common <- exp(fit$lower.common)
    base$upper_common <- exp(fit$upper.common)
    base$p_common <- fit$pval.common
    base$I2 <- fit$I2
    base$Q <- fit$Q
    base$p_Q <- fit$pval.Q
    if (random_effects && after >= 2) {
      base$rr_random <- exp(fit$TE.random)
      base$lower_random <- exp(fit$lower.random)
      base$upper_random <- exp(fit$upper.random)
      base$p_random <- fit$pval.random
      base$tau2 <- fit$tau^2
    }
    base
  })
  do.call(rbind, rows)
}

read_reference <- function(path) {
  ref <- read.csv(path, check.names = FALSE, stringsAsFactors = FALSE)
  value <- ref[["Rate Ratio (95% CI)"]]
  pattern <- "^\\s*([0-9.]+)\\s*\\(\\s*([0-9.]+)\\s*-\\s*([0-9.]+)\\s*\\)"
  pieces <- regexec(pattern, value)
  matches <- regmatches(value, pieces)
  ref$rr_reference <- as.numeric(vapply(matches, function(x) if (length(x) >= 4) x[2] else NA_character_, ""))
  ref$lower_reference <- as.numeric(vapply(matches, function(x) if (length(x) >= 4) x[3] else NA_character_, ""))
  ref$upper_reference <- as.numeric(vapply(matches, function(x) if (length(x) >= 4) x[4] else NA_character_, ""))
  ref
}

compare_reference <- function(results, reference) {
  joined <- merge(results, reference, by.x = "endpoint", by.y = "Endpoint", all.x = TRUE)
  use <- joined$status == "pooled_meta" & !is.na(joined$rr_reference)
  x <- joined[use, , drop = FALSE]
  x$derived_significant <- x$p_common < 0.05
  x$reference_significant <- x$lower_reference > 1 | x$upper_reference < 1
  x$significance_agreement <- x$derived_significant == x$reference_significant
  x$direction_agreement <- sign(log(x$rr_common)) == sign(log(x$rr_reference))
  metrics <- data.frame(
    outcomes_compared = nrow(x),
    significance_agreement = sum(x$significance_agreement),
    direction_agreement = sum(x$direction_agreement),
    spearman_log_rr = ifelse(nrow(x) >= 3, cor(log(x$rr_common), log(x$rr_reference), method = "spearman"), NA_real_),
    median_absolute_log_rr_difference = ifelse(nrow(x) > 0, median(abs(log(x$rr_common) - log(x$rr_reference))), NA_real_)
  )
  list(endpoint = x, metrics = metrics)
}
