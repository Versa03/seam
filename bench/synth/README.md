# Synthetic benchmark functions

Thirty small pure functions measure annotation-free strategy synthesis.
The set is synthetic, written for this repo; it approximates ordinary utility code.
Mix: 8 string, 6 numeric, 6 collection, 5 narrow multi-parameter, 5 with defaults/keyword-only/None handling.
Each function is 8-40 lines, has no annotations and at least two branches.
Intentionally narrow-domain (most naive inputs raise): parse_kv_pair, parse_iso_date,
validate_username, mask_email, round_to_step, int_to_base, discount_price, split_bill,
chunk_list, format_template, compare_versions, add_days, list_at, get_path, apply_tax.
Every function stays pure (no I/O, clock access or shared state).
