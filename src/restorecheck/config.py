"""Configuration loading and validation (SPEC §4).

Turns the YAML file into validated models: ``${VAR}`` and ``${VAR:-default}`` interpolation from the
environment, duration and size parsing, merging of ``defaults`` into every target, and rejection of
unknown keys so that typos never pass silently. Errors name the bad key, never a secret value.
"""
