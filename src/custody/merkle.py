"""Merkle tree with inclusion proofs, following the RFC 6962 hashing rules.

Leaves and inner nodes use different prefixes (0x00 and 0x01), so a leaf can
never be passed off as an inner node.
"""
from __future__ import annotations

import hashlib

EMPTY_ROOT = hashlib.sha256(b"").digest()


def leaf_hash(data: bytes) -> bytes:
    return hashlib.sha256(b"\x00" + data).digest()


def node_hash(left: bytes, right: bytes) -> bytes:
    return hashlib.sha256(b"\x01" + left + right).digest()


def _split(n: int) -> int:
    """Largest power of two strictly less than n (n >= 2)."""
    k = 1
    while k * 2 < n:
        k *= 2
    return k


def root(leaves: list[bytes]) -> bytes:
    """Root of the tree built from already-hashed leaves."""
    n = len(leaves)
    if n == 0:
        return EMPTY_ROOT
    if n == 1:
        return leaves[0]
    k = _split(n)
    return node_hash(root(leaves[:k]), root(leaves[k:]))


def inclusion_proof(leaves: list[bytes], index: int) -> list[bytes]:
    """Sibling hashes needed to rebuild the root from leaves[index]."""
    n = len(leaves)
    if not 0 <= index < n:
        raise IndexError("leaf index out of range")
    if n == 1:
        return []
    k = _split(n)
    if index < k:
        return inclusion_proof(leaves[:k], index) + [root(leaves[k:])]
    return inclusion_proof(leaves[k:], index - k) + [root(leaves[:k])]


def _root_from_proof(leaf: bytes, index: int, size: int, proof: list[bytes]):
    if size == 1:
        return leaf if not proof else None
    if not proof:
        return None
    k = _split(size)
    sibling, rest = proof[-1], proof[:-1]
    if index < k:
        sub = _root_from_proof(leaf, index, k, rest)
        return None if sub is None else node_hash(sub, sibling)
    sub = _root_from_proof(leaf, index - k, size - k, rest)
    return None if sub is None else node_hash(sibling, sub)


def verify_inclusion(
    leaf: bytes, index: int, size: int, proof: list[bytes], expected_root: bytes
) -> bool:
    """True if `leaf` sits at `index` in a tree of `size` leaves with this root."""
    if not 0 <= index < size:
        return False
    return _root_from_proof(leaf, index, size, proof) == expected_root
