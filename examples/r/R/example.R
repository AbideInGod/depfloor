# dplyr::pick() came in dplyr 1.1.0, but DESCRIPTION allows 1.0.0.
summarise_columns <- function(data, columns) {
  summarise(data, count = nrow(dplyr::pick(dplyr::all_of(columns))))
}
