"""Domain message builders and holder constants.

These functions produce canonical bytes for cryptographic binding. The
comparison of these bytes is not signature verification and not hardware
provenance.
"""

from __future__ import annotations

import base64
from typing import Any

from runspecimen.hashutil import canonical_json_bytes

PROTOCOL = 1
DEVICE_CHALLENGE_DOMAIN = "holder-device-p256-v1"
EXACT_RUN_DOMAIN = "holder-exact-run-v1"
PHONE_RECEIPT_DOMAIN = "holder-phone-receipt-v1"
PHONE_RECEIPT_OUTCOME = "verified-consumed"

POLICIES = frozenset({"local", "companion", "dual"})
_PHRASE = "APPROVE"
_DEVICES = {
    "local": frozenset({"mac"}),
    "companion": frozenset({"phone"}),
    "dual": frozenset({"mac", "phone"}),
}
_RESIDUALS = (
    "The dynamic linker and system libraries are not part of the snapshot.",
    "A system interpreter outside the workspace stays live; only its digest is bound.",
    "Relative writes still use the live workspace cwd; only named workspace inputs are snapshotted.",
    "Administrator or root can still defeat this holder.",
    "Unprivileged tests do not prove installed protection.",
    "A software test double is not hardware and is refused when installed_protection is set.",
)


def bound_device_message(
    *,
    holder_id: str,
    generation: int,
    role: str,
    expiry: int,
    nonce: str,
    challenge: bytes,
) -> bytes:
    """Canonical bytes a device signature must cover.

    Comparison of these bytes is not signature verification and not hardware
    provenance. ``verify_native_p256`` is the verification step.
    """

    return canonical_json_bytes(
        {
            "challenge": base64.b64encode(challenge).decode("ascii"),
            "domain": DEVICE_CHALLENGE_DOMAIN,
            "expiry": int(expiry),
            "generation": int(generation),
            "holder_id": holder_id,
            "nonce": nonce,
            "role": role,
        }
    )


def bound_phone_receipt(
    *,
    holder_id: str,
    generation: int,
    challenge_id: str,
    challenge: str,
    phone_fingerprint: str,
    mac_public_key: str,
) -> bytes:
    """Canonical holder receipt. A caller verified flag is not this message."""

    return canonical_json_bytes(
        {
            "challenge": challenge,
            "challenge_id": challenge_id,
            "domain": PHONE_RECEIPT_DOMAIN,
            "generation": int(generation),
            "holder_id": holder_id,
            "mac_public_key": mac_public_key,
            "outcome": PHONE_RECEIPT_OUTCOME,
            "phone_fingerprint": phone_fingerprint,
        }
    )


def bound_exact_run(
    *,
    holder_id: str,
    payload_digest: str,
    launch_argv: list[str],
    nonce: str,
    policy: str,
    generation: int,
    key_generation: int,
    expiry: int,
) -> bytes:
    """Canonical bytes for one bounded run. This is not an enrollment challenge.

    The signature covers policy, enrollment generation, key generation, and
    expiry as well as the snapshot payload and launch. Reaching consume and
    execute from this message is not a completed production run.
    """

    return canonical_json_bytes(
        {
            "domain": EXACT_RUN_DOMAIN,
            "expiry": int(expiry),
            "generation": int(generation),
            "holder_id": holder_id,
            "key_generation": int(key_generation),
            "launch_argv": list(launch_argv),
            "nonce": nonce,
            "payload_digest": payload_digest,
            "policy": policy,
        }
    )
