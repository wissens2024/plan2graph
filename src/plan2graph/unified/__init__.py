"""Unified multi-country vector schema (u-0.1) — converters from external datasets.

Design: docs/DATA.md §9 (9.3 schema, 9.6 role vocabulary). Raw data stays read-only in data/raw/external/;
converted output goes to data/staging/unified/<dataset>/ (gitignored). The older adapters/ package targets the
earlier topology schema and is left as is.
"""
SCHEMA_VERSION = "u-0.1"
