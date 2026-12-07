# The analysis uses only outcome-level, trial-level prepared inputs. It does
# not read licensed PT labels/codes, the source registry, or a mapping crosswalk.
analysis_files <- c(SAE = "sae.csv", OAE = "oae.csv", OAE_SAE = "oae_sae_combined.csv")

read_utf8_csv <- function(path) {
  data <- read.csv(path, stringsAsFactors = FALSE, check.names = FALSE, encoding = "UTF-8")
  names(data)[1] <- sub("^\ufeff", "", names(data)[1])
  data
}

read_analysis <- function(repo, analysis, proxy) {
  path <- file.path(repo, "statin_validation", "meta_analysis", "inputs", analysis_files[[analysis]])
  dat <- read_utf8_csv(path)
  required <- c("nct_id", "endpoint", "proxy", "event_e", "n_e", "event_c", "n_c")
  if (!all(required %in% names(dat))) stop("Missing prepared input columns: ", basename(path))
  dat <- dat[dat$proxy == proxy, required, drop = FALSE]
  if (nrow(dat) == 0 || anyNA(dat) || any(!nzchar(dat$endpoint)) ||
      any(!grepl("^NCT[0-9]{8}$", dat$nct_id)) ||
      anyDuplicated(dat[c("endpoint", "nct_id")])) {
    stop("Empty, missing or duplicate trial/outcome input: ", analysis, "/", proxy)
  }
  numeric_cols <- c("event_e", "n_e", "event_c", "n_c")
  if (!all(vapply(dat[numeric_cols], function(x) is.numeric(x) && all(is.finite(x) & x == trunc(x)), TRUE)) ||
      any(dat$event_e < 0 | dat$event_c < 0 | dat$n_e < 0 | dat$n_c < 0 |
          dat$event_e > dat$n_e | dat$event_c > dat$n_c)) stop("Invalid prepared counts: ", analysis)
  dat
}

analyse_outcomes <- function(dat, random_effects = FALSE) {
  if (!requireNamespace("meta", quietly = TRUE)) stop("Install meta 8.5-0 (see statin_validation/README.md).")
  rows <- lapply(sort(unique(dat$endpoint)), function(endpoint_name) {
    all <- dat[dat$endpoint == endpoint_name, , drop = FALSE]
    eligible <- all[all$n_e > 0 & all$n_c > 0, , drop = FALSE]
    double_zero <- eligible$event_e == 0 & eligible$event_c == 0
    x <- eligible[!double_zero, , drop = FALSE]
    k <- nrow(x)
    pooled <- k >= 2L
    out <- data.frame(
      endpoint = endpoint_name, trials_available = nrow(all),
      trials_positive_denominator = nrow(eligible), trials_estimable = k,
      single_zero = sum(xor(eligible$event_e == 0, eligible$event_c == 0)),
      double_zero = sum(double_zero), invalid_denominator_rows = nrow(all) - nrow(eligible),
      status = if (pooled) "pooled_meta" else if (k == 1L) "single_trial" else
        if (nrow(eligible) == 0L) "not_estimable_invalid_denominator" else "not_estimable_double_zero",
      common_fit_status = "not_attempted",
      random_fit_status = if (pooled) "not_requested" else if (k == 1L) "not_applicable" else "not_attempted",
      rr_common = NA_real_, lower_common = NA_real_, upper_common = NA_real_, p_common = NA_real_,
      rr_random = NA_real_, lower_random = NA_real_, upper_random = NA_real_, p_random = NA_real_,
      I2 = NA_real_, Q = NA_real_, p_Q = NA_real_, tau2 = NA_real_,
      common_fit_error = NA_character_, random_fit_error = NA_character_)
    if (k == 0L) return(out)
    # Match the archived runner. If REML fails, fit MH only; no substitute
    # random-effects result is ever reported for that outcome.
    model <- function(random, tau) meta::metabin(
      event.e = event_e, n.e = n_e, event.c = event_c, n.c = n_c,
      studlab = nct_id, data = x, sm = "RR", method = "MH",
      common = TRUE, random = random, method.tau = tau,
      method.random.ci = "HK", adhoc.hakn.ci = "se",
      incr = 0.5, method.incr = "only0", allstudies = FALSE)
    catch_fit <- function(expr) tryCatch(expr, error = identity)
    requested <- random_effects && pooled
    fit <- catch_fit(model(requested, if (requested || !pooled) "REML" else "DL"))
    if (inherits(fit, "error") && requested) {
      out$random_fit_error <- conditionMessage(fit)
      out$random_fit_status <- "failed_common_only"
      fit <- catch_fit(model(FALSE, "DL"))
    }
    if (inherits(fit, "error")) {
      out$status <- "meta_error"
      out$common_fit_status <- "failed"
      out$common_fit_error <- conditionMessage(fit)
      if (requested) out$random_fit_status <- "failed"
      return(out)
    }
    out$rr_common <- exp(fit$TE.common)
    out$lower_common <- exp(fit$lower.common)
    out$upper_common <- exp(fit$upper.common)
    out$p_common <- fit$pval.common
    out$I2 <- fit$I2
    out$Q <- fit$Q
    out$p_Q <- fit$pval.Q
    out$common_fit_status <- if (valid_effect(out, "common")) "success" else "invalid_estimate"
    if (out$common_fit_status != "success") out$status <- "meta_error"
    if (requested && is.na(out$random_fit_error)) {
      out$rr_random <- exp(fit$TE.random)
      out$lower_random <- exp(fit$lower.random)
      out$upper_random <- exp(fit$upper.random)
      out$p_random <- fit$pval.random
      out$tau2 <- fit$tau^2
      out$random_fit_status <- if (valid_effect(out, "random")) "success" else "invalid_estimate"
    }
    out
  })
  do.call(rbind, rows)
}

valid_effect <- function(x, model, require_p = TRUE) {
  rr <- x[[paste0("rr_", model)]]
  lo <- x[[paste0("lower_", model)]]
  hi <- x[[paste0("upper_", model)]]
  valid <- is.finite(rr) & is.finite(lo) & is.finite(hi) & rr > 0 & lo > 0 & hi >= lo
  if (require_p) {
    p <- x[[paste0("p_", model)]]
    valid <- valid & is.finite(p) & p >= 0 & p <= 1
  }
  valid
}

normalise_endpoint <- function(x) {
  x <- tolower(x)
  x <- gsub("liver function test", "lft", x, fixed = TRUE)
  x <- gsub("thrombocytopaenia", "thrombocytopenia", x, fixed = TRUE)
  trimws(gsub(" +", " ", gsub("[^a-z0-9]+", " ", x)))
}

read_reference <- function(path) {
  ref <- read_utf8_csv(path)
  value <- ref[["Rate Ratio (95% CI)"]]
  if (is.null(value) || is.null(ref$Endpoint)) stop("Missing CTT reference column")
  parse <- function(x) {
    if (is.na(x)) return(rep(NA_real_, 3L))
    numbers <- regmatches(x, gregexpr("[0-9]+(?:\\.[0-9]+)?", x, perl = TRUE))[[1]]
    if (length(numbers) < 3L) return(rep(NA_real_, 3L))
    as.numeric(numbers[1:3])
  }
  values <- t(vapply(value, parse, numeric(3)))
  ref$rr_reference <- values[, 1]
  ref$lower_reference <- values[, 2]
  ref$upper_reference <- values[, 3]
  ref$endpoint_key <- normalise_endpoint(ref$Endpoint)
  if (anyDuplicated(ref$endpoint_key)) stop("Duplicate CTT reference join keys")
  ref
}

compare_reference <- function(results, reference) {
  results$endpoint_key <- normalise_endpoint(results$endpoint)
  if (anyDuplicated(results$endpoint_key)) stop("Duplicate CTG outcome join keys")
  x <- merge(reference, results, by = "endpoint_key", all = TRUE, sort = FALSE)
  pooled <- !is.na(x$status) & x$status == "pooled_meta"
  ref_valid <- with(x, is.finite(rr_reference) & is.finite(lower_reference) &
                       is.finite(upper_reference) & rr_reference > 0 & lower_reference > 0 &
                       upper_reference >= lower_reference)
  use <- pooled & valid_effect(x, "common", require_p = FALSE) & ref_valid
  direction <- use & x$rr_reference != 1
  x$analysis_status <- ifelse(!is.na(x$status), x$status, "not_represented")
  x$included_in_significance <- use
  x$included_in_direction <- direction
  x$included_in_effect_size <- use
  x$direction_exclusion_reason <- ifelse(!use, "not_matched_pooled_with_both_estimates",
    ifelse(!direction, "reference_rr_reported_as_1.00", NA_character_))
  x$derived_significant <- ifelse(use, x$lower_common > 1 | x$upper_common < 1, NA)
  x$reference_significant <- ifelse(ref_valid, x$lower_reference > 1 | x$upper_reference < 1, NA)
  x$significance_agreement <- x$derived_significant == x$reference_significant
  x$direction_agreement <- ifelse(direction,
    sign(x$rr_common - 1) == sign(x$rr_reference - 1), NA)
  left <- log(x$rr_common[use])
  right <- log(x$rr_reference[use])
  x$absolute_log_rr_difference <- ifelse(use, abs(log(x$rr_common) - log(x$rr_reference)), NA_real_)
  n <- sum(use)
  both_sig <- sum(x$derived_significant[use] & x$reference_significant[use])
  both_nonsig <- sum(!x$derived_significant[use] & !x$reference_significant[use])
  ctg_only <- sum(x$derived_significant[use] & !x$reference_significant[use])
  ctt_only <- sum(!x$derived_significant[use] & x$reference_significant[use])
  observed <- if (n) (both_sig + both_nonsig) / n else NA_real_
  expected <- if (n) ((both_sig + ctg_only) * (both_sig + ctt_only) +
                     (both_nonsig + ctt_only) * (both_nonsig + ctg_only)) / n^2 else NA_real_
  metrics <- data.frame(
    outcomes_compared = n, significance_agreement = both_sig + both_nonsig,
    observed_agreement = observed, expected_agreement = expected,
    cohen_kappa = if (n && expected < 1) (observed - expected) / (1 - expected) else NA_real_,
    both_significant = both_sig, both_nonsignificant = both_nonsig,
    ctg_only_significant = ctg_only, ctt_only_significant = ctt_only,
    direction_eligible = sum(direction), direction_excluded_reference_null = sum(use & !direction),
    direction_agreement = sum(x$direction_agreement, na.rm = TRUE),
    effect_size_eligible = n,
    spearman_log_rr = if (n >= 3L && length(unique(left)) > 1L && length(unique(right)) > 1L)
      cor(left, right, method = "spearman") else NA_real_,
    median_absolute_log_rr_difference = if (n) median(abs(left - right)) else NA_real_
  )
  list(endpoint = x, metrics = metrics)
}

reference_display <- function(comparison) {
  # Supplementary Table S6 displays two known outcome-label variants together for transparency.
  # These labels are reference outcomes, not an AE/PT crosswalk. Match after
  # calculating Table 3; do not change the frozen comparison set or FDR.
  aliases <- c("Dementia including Alzheimer's" = "Dementia including Alzheimer's disease",
               "Vision impairment" = "Visual impairment")
  out <- comparison[!is.na(comparison$Endpoint), , drop = FALSE]
  variants <- comparison[is.na(comparison$Endpoint), , drop = FALSE]
  result_columns <- setdiff(names(comparison),
    c("endpoint_key", "Endpoint", "Event_Statin", "Event_Placebo",
      "Rate Ratio (95% CI)", "rr_reference", "lower_reference", "upper_reference",
      "reference_significant"))
  for (title in names(aliases)) {
    i <- which(out$Endpoint == title & is.na(out$endpoint))
    j <- which(variants$endpoint == aliases[[title]])
    if (!length(i) || !length(j)) next
    stopifnot(length(i) == 1L, length(j) == 1L)
    out[i, result_columns] <- variants[j, result_columns]
    out$analysis_status[i] <- paste0(out$status[i], "_name_unmatched")
    out$direction_exclusion_reason[i] <- "label_variant_display_only"
  }
  out
}

adjust_primary_fdr <- function(results, analysis) {
  for (model in c("common", "random")) {
    valid <- results$status == "pooled_meta" & valid_effect(results, model)
    status_name <- if (model == "common") "common_fit_status" else "random_fit_status"
    valid <- valid & results[[status_name]] == "success"
    eligible <- valid & analysis == "SAE"
    results[[paste0(model, "_valid_pooled_test")]] <- valid
    results[[paste0(model, "_primary_sae_fdr")]] <- eligible
    for (method in c("BH", "BY")) {
      adjusted <- rep(NA_real_, nrow(results))
      adjusted[eligible] <- p.adjust(results[[paste0("p_", model)]][eligible], method = method)
      results[[paste0("p_", model, "_", tolower(method))]] <- adjusted
    }
  }
  results
}

fdr_summary <- function(results, analysis) {
  do.call(rbind, lapply(c("common", "random"), function(model) {
    valid <- results[[paste0(model, "_valid_pooled_test")]]
    primary <- results[[paste0(model, "_primary_sae_fdr")]]
    data.frame(
      analysis = analysis, model = model,
      valid_pooled_tests = sum(valid), nominal_p_below_0.05 = sum(results[[paste0("p_", model)]][valid] < 0.05),
      primary_family_tests = sum(primary),
      bh_below_0.05 = if (any(primary)) sum(results[[paste0("p_", model, "_bh")]][primary] < 0.05) else NA_integer_,
      by_below_0.05 = if (any(primary)) sum(results[[paste0("p_", model, "_by")]][primary] < 0.05) else NA_integer_
    )
  }))
}
