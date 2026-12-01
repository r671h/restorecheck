"""Checks against a restored database (SPEC §7).

Each assertion yields its name, whether it passed, the observed and expected values and a message.
All configured assertions run even if one fails. SQL assertions run in a read-only transaction with
a statement timeout.
"""
