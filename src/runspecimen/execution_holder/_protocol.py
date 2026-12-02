"""Wire protocol functions for the execution holder.

These functions handle message authentication, sealing, dispatch, and history
management for the holder IPC protocol.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from runspecimen.hashutil import canonical_json_bytes

from ._domains import PROTOCOL
from ._exceptions import HolderRefusal

if TYPE_CHECKING:
    from ._holder import ExecutionHolder


def message_mac(secret_hex: str, payload: dict[str, Any]) -> str:
    try:
        key = bytes.fromhex(secret_hex)
    except ValueError as exc:
        raise HolderRefusal("caller secret is not hex") from exc
    return hmac.new(key, canonical_json_bytes(payload), hashlib.sha256).hexdigest()


def seal(secret_hex: str, *, caller_id: str, body: dict[str, Any]) -> dict[str, Any]:
    covered = {"protocol": PROTOCOL, "caller_id": caller_id, "body": body}
    return {**covered, "mac": message_mac(secret_hex, covered)}


def open_sealed(secret_hex: str, message: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(message, dict):
        raise HolderRefusal("holder message is not an object")
    if message.get("protocol") != PROTOCOL:
        raise HolderRefusal("holder protocol downgrade or unknown version")
    mac = message.get("mac")
    covered = {
        "protocol": message.get("protocol"),
        "caller_id": message.get("caller_id"),
        "body": message.get("body"),
    }
    if not isinstance(mac, str) or not hmac.compare_digest(mac, message_mac(secret_hex, covered)):
        raise HolderRefusal("caller authentication failed")
    body = message.get("body")
    if not isinstance(body, dict):
        raise HolderRefusal("holder body is missing")
    return body


def _has_history(root: Path) -> bool:
    return any(
        (root / name).exists()
        for name in ("enrollment.json", "policy.json", "spent.json", "lease.json", "devices.json")
    )


def dispatch(holder: "ExecutionHolder", body: dict[str, Any], *, caller_id: str) -> dict[str, Any]:
    op = body.get("op")
    clock = None
    if op == "native-enroll":
        raise HolderRefusal("native enrollment cannot be selected from wire input")
    if op == "issue-device-challenge":
        peer = body.get("_peer_uid")
        if not isinstance(peer, int):
            raise HolderRefusal("ipc peer is missing")
        return holder.issue_device_challenge(str(body.get("role")), peer_uid=peer)
    if op == "cancel-device-challenge":
        peer = body.get("_peer_uid")
        if not isinstance(peer, int):
            raise HolderRefusal("ipc peer is missing")
        return holder.cancel_device_challenge(str(body.get("role")), peer_uid=peer)
    if op == "submit-device-signature":
        peer = body.get("_peer_uid")
        if not isinstance(peer, int):
            raise HolderRefusal("ipc peer is missing")
        return holder.submit_device_signature(body, peer_uid=peer)
    if op == "prepare-phone-receipt":
        peer = body.get("_peer_uid")
        if not isinstance(peer, int):
            raise HolderRefusal("ipc peer is missing")
        return holder.prepare_phone_receipt(body, peer_uid=peer)
    if op == "seal-phone-receipt":
        peer = body.get("_peer_uid")
        if not isinstance(peer, int):
            raise HolderRefusal("ipc peer is missing")
        return holder.seal_phone_receipt(body, peer_uid=peer)
    if op == "session-generation":
        return holder.session_generation()
    if op == "issue-exact-run":
        peer = body.get("_peer_uid")
        if not isinstance(peer, int):
            raise HolderRefusal("ipc peer is missing")
        return holder.issue_exact_run(body, peer_uid=peer)
    if op == "authorize-exact-run":
        peer = body.get("_peer_uid")
        if not isinstance(peer, int):
            raise HolderRefusal("ipc peer is missing")
        return holder.authorize_exact_run(body, peer_uid=peer)
    if op == "execute-exact-run":
        signatures = body.get("signatures")
        if not isinstance(signatures, dict):
            raise HolderRefusal("device signature verification failed")
        peer_uid = body.get("_peer_uid")
        peer_gid = body.get("_peer_gid")
        human = holder.exact_run_execute_human(str(body.get("nonce")), signatures)
        result = holder.execute(
            token=str(body.get("nonce")),
            human=human,
            peer_uid=int(peer_uid) if isinstance(peer_uid, int) else None,
            peer_gid=int(peer_gid) if isinstance(peer_gid, int) else None,
        )
        result = dict(result)
        result["run_integration_complete"] = False
        result["e2_closed"] = False
        return result
    if op == "enroll":
        if caller_id != "bootstrap":
            raise HolderRefusal("only the bootstrap caller can enroll")
        human = body.get("human")
        return holder.enroll(
            str(body.get("new_caller_id")),
            human if isinstance(human, dict) else {},
            now=clock,
        )
    if caller_id == "bootstrap":
        raise HolderRefusal("bootstrap caller cannot operate after enroll")
    human = body.get("human")
    human_dict = human if isinstance(human, dict) else {}
    if op == "set-policy":
        return holder.set_policy(human_dict, now=clock)
    if op == "pair":
        return holder.pair_device(str(body.get("device_id")), human_dict, now=clock)
    if op == "replace-key":
        return holder.replace_device_key(str(body.get("device_id")), human_dict, now=clock)
    if op == "rotate":
        return holder.rotate_caller(human_dict, now=clock)
    if op == "revoke":
        return holder.revoke_device(str(body.get("device_id")), human_dict, now=clock)
    if op == "consume":
        files = body.get("files")
        if not isinstance(files, list):
            raise HolderRefusal("consume files are missing")
        pairs = [(str(item[0]), str(item[1])) for item in files if isinstance(item, list) and len(item) == 2]
        if len(pairs) != len(files):
            raise HolderRefusal("consume files are malformed")
        binding = body.get("binding")
        return holder.consume(
            nonce=str(body.get("nonce")),
            policy=str(body.get("policy")),
            human=human_dict,
            workspace=Path(str(body.get("workspace"))),
            files=pairs,
            binding=binding if isinstance(binding, dict) else None,
            now=clock,
        )
    if op == "execute":
        if "interpreter" in body or "interpreter_args" in body:
            raise HolderRefusal("execute refuses caller-supplied interpreter overrides")
        peer_uid = body.get("_peer_uid")
        peer_gid = body.get("_peer_gid")
        if "run_uid" in body or "run_gid" in body:
            raise HolderRefusal("execute refuses caller-supplied payload identity")
        return holder.execute(
            token=str(body.get("token")),
            human=human_dict,
            now=clock,
            peer_uid=int(peer_uid) if isinstance(peer_uid, int) else None,
            peer_gid=int(peer_gid) if isinstance(peer_gid, int) else None,
        )
    if op == "cancel":
        return holder.cancel_uncertain(str(body.get("token")), human_dict, now=clock)
    if op == "note-absent":
        return holder.note_child_absent(str(body.get("token")), human_dict, now=clock)
    raise HolderRefusal("unknown holder operation")


def handle_message(
    holder: "ExecutionHolder",
    message: dict[str, Any],
    *,
    bootstrap_secret: str,
    peer_uid: int | None = None,
    peer_gid: int | None = None,
) -> dict[str, Any]:
    caller_id = message.get("caller_id") if isinstance(message, dict) else None
    if not isinstance(caller_id, str):
        raise HolderRefusal("caller id is missing")
    secret = bootstrap_secret if caller_id == "bootstrap" else holder.caller_secret(caller_id)
    body = open_sealed(secret, message)
    if body.get("protocol") not in (None, PROTOCOL):
        raise HolderRefusal("holder protocol downgrade or unknown version")
    if peer_uid is not None:
        body = dict(body)
        body["_peer_uid"] = int(peer_uid)
        if peer_gid is not None:
            body["_peer_gid"] = int(peer_gid)
    result = dispatch(holder, body, caller_id=caller_id)
    if isinstance(result, dict) and isinstance(body.get("request_id"), str):
        result = dict(result)
        result["request_id"] = body["request_id"]
    return seal(secret, caller_id="holder", body=result)


def unlink_replay_history(root: Path) -> None:
    """Test helper: remove only the replay file from an initialized holder."""
    path = Path(root) / "spent.json"
    os.unlink(path)
