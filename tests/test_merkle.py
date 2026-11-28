from custody import AccessLog, verify_receipt
from custody import merkle


def leaves(n):
    return [merkle.leaf_hash(f"entry-{i}".encode()) for i in range(n)]


def test_every_proof_verifies_for_many_tree_sizes():
    for n in range(1, 40):
        ls = leaves(n)
        r = merkle.root(ls)
        for i in range(n):
            assert merkle.verify_inclusion(ls[i], i, n, merkle.inclusion_proof(ls, i), r)


def test_changed_leaf_fails():
    ls = leaves(9)
    r = merkle.root(ls)
    proof = merkle.inclusion_proof(ls, 4)
    forged = merkle.leaf_hash(b"something else")
    assert not merkle.verify_inclusion(forged, 4, 9, proof, r)


def test_wrong_position_or_size_fails():
    ls = leaves(9)
    r = merkle.root(ls)
    proof = merkle.inclusion_proof(ls, 4)
    assert not merkle.verify_inclusion(ls[4], 5, 9, proof, r)
    assert not merkle.verify_inclusion(ls[4], 4, 9, proof[:-1], r)


def test_leaf_cannot_pose_as_inner_node():
    a, b = leaves(2)
    assert merkle.node_hash(a, b) != merkle.leaf_hash(a + b)


def test_receipt_roundtrip_and_tamper_detection():
    log = AccessLog()
    for i in range(6):
        log.append("dr-lee", "opened", f"study-{i}", ts=1000.0 + i)
    receipt = log.receipt(3)
    assert verify_receipt(receipt)
    receipt["entry"]["actor"] = "unknown party"
    assert not verify_receipt(receipt)


def test_signed_tree_head():
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    except ImportError:
        return
    key = Ed25519PrivateKey.generate()
    log = AccessLog(signing_key=key)
    for i in range(5):
        log.append("patient", "shared", "ct-chest", ts=2000.0 + i)
    receipt = log.receipt(2)
    assert verify_receipt(receipt, key.public_key())
    # The tree size is not bound by the proof itself. The signature binds it.
    resized = {**receipt, "tree_head": {**receipt["tree_head"], "size": 6}}
    assert not verify_receipt(resized, key.public_key())
    receipt["tree_head"]["root"] = "00" * 32
    assert not verify_receipt(receipt, key.public_key())
