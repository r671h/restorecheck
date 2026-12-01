"""Prometheus metrics (SPEC §8).

Defines the ``restorecheck_*`` metrics and exports them: an HTTP endpoint in ``serve`` mode, and a
node_exporter textfile (written atomically) or a Pushgateway push in ``run`` mode.
"""
