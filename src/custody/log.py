"""Append-only access log that patients can verify without trusting the server."""
from __future__ import annotations

import json
import time

from . import merkle


def canonical(entry: dict) -> bytes:
    """One stable byte encoding per entry, so everyone hashes the same thing."""
    return json.dumps(entry, sort_keys=True, separators=(",", ":")).encode()


def _head_message(size: int, root_hex: str) -> bytes:
    return f"custody-tree-head:{size}:{root_hex}".encode()


class AccessLog:
    def __init__(self, signing_key=None):
        self._entries: list[dict] = []
        self._leaves: list[bytes] = []
        self._key = signing_key  # optional Ed25519 private key

    def __len__(self) -> int:
        return len(self._entries)

    def append(self, actor: str, action: str, study: str, ts: float | None = None) -> int:
        entry = {
            "actor": actor,
            "action": action,
            "study": study,
            "ts": time.time() if ts is None else ts,
        }
        self._entries.append(entry)
        self._leaves.append(merkle.leaf_hash(canonical(entry)))
        return len(self._entries) - 1

    def tree_head(self) -> dict:
        size = len(self._entries)
        root_hex = merkle.root(self._leaves).hex()
        head = {"size": size, "root": root_hex}
        if self._key is not None:
            head["signature"] = self._key.sign(_head_message(size, root_hex)).hex()
        return head

    def recent_entries(self, limit: int = 50) -> list[dict]:
        """Summaries of the latest accesses, ordered newest first."""
        start = max(0, len(self) - limit)
        return [
            {"index": index, **self._entries[index]}
            for index in range(len(self) - 1, start - 1, -1)
        ]

    def receipt(self, index: int) -> dict:
        """Everything a patient needs to check one access entry."""
        return {
            "entry": self._entries[index],
            "index": index,
            "proof": [h.hex() for h in merkle.inclusion_proof(self._leaves, index)],
            "tree_head": self.tree_head(),
        }


def verify_receipt(receipt: dict, public_key=None) -> bool:
    """Check a receipt on the patient's side. Needs no server access."""
    head = receipt["tree_head"]
    if public_key is not None:
        from cryptography.exceptions import InvalidSignature

        try:
            public_key.verify(
                bytes.fromhex(head.get("signature", "")),
                _head_message(head["size"], head["root"]),
            )
        except (InvalidSignature, ValueError):
            return False
    return merkle.verify_inclusion(
        merkle.leaf_hash(canonical(receipt["entry"])),
        receipt["index"],
        head["size"],
        [bytes.fromhex(p) for p in receipt["proof"]],
        bytes.fromhex(head["root"]),
    )
