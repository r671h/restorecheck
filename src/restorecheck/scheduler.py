"""Scheduling for daemon mode (SPEC §9).

Runs each target on its cron schedule, never starts a second run of a target that is still running,
limits concurrent restores globally and stops gracefully on SIGTERM.
"""
