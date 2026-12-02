"""Developer ID execution holder core.

This package provides the execution holder state machine for Developer ID
products. The holder manages enrollment, devices, policy, consume, and lease
records with cryptographic verification.

An unprivileged test adapter may construct the holder with ``allow_test_double``.
That adapter runs as the same user, so a passing test is not installed
protection. A typed phrase is never an authorization method.
"""

from ._domains import (
    DEVICE_CHALLENGE_DOMAIN,
    EXACT_RUN_DOMAIN,
    PHONE_RECEIPT_DOMAIN,
    PHONE_RECEIPT_OUTCOME,
    POLICIES,
    PROTOCOL,
    _DEVICES,
    _PHRASE,
    _RESIDUALS,
    bound_device_message,
    bound_exact_run,
    bound_phone_receipt,
)
from ._exceptions import HolderRefusal
from ._holder import ExecutionHolder
from ._protocol import (
    _has_history,
    dispatch,
    handle_message,
    message_mac,
    open_sealed,
    seal,
    unlink_replay_history,
)

__all__ = [
    "DEVICE_CHALLENGE_DOMAIN",
    "EXACT_RUN_DOMAIN",
    "ExecutionHolder",
    "HolderRefusal",
    "PHONE_RECEIPT_DOMAIN",
    "PHONE_RECEIPT_OUTCOME",
    "POLICIES",
    "PROTOCOL",
    "_DEVICES",
    "_PHRASE",
    "_RESIDUALS",
    "_has_history",
    "bound_device_message",
    "bound_exact_run",
    "bound_phone_receipt",
    "dispatch",
    "handle_message",
    "message_mac",
    "open_sealed",
    "seal",
    "unlink_replay_history",
]
