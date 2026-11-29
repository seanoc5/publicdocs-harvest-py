"""Senders: deliver harvested items to a target (a search server, an analysis service, ...).

Each target has its own ledger (``sent-<target>.jsonl`` beside ``meta.jsonl``), so a target that is down only
delays that target, and a re-run resends only new or changed (different sha256) items.
"""
