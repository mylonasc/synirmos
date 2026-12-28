"""Explicit write policy for hosted applications."""

from .write_admission import WriteHistoryLimits, WritePolicyError, WriteScope

__all__ = ["WriteHistoryLimits", "WritePolicy", "WritePolicyError"]


class WritePolicy(WriteScope):
    """Host-issued write scope after authentication; never accept from model output."""
