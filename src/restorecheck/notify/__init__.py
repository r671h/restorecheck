"""Notifications (SPEC §8).

Sends short run results to Telegram, Slack or a generic webhook according to the ``on`` policy
(failure, always or change). A failed notification is logged and counted but never changes the exit
code.
"""
