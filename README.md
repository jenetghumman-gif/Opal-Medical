# Custody

A tamper-evident access log for shared medical imaging. When a patient shares a
scan, every access is recorded in a Merkle tree. The service signs the tree
head, and the patient can check a short proof that a given access is in the log.
If the server edits or hides an entry, the check fails.

This is a portfolio project. It uses synthetic data only and is not a medical
device or a compliance product.

## How it works

- `merkle.py`: Merkle tree and inclusion proofs, using the RFC 6962 hashing
  rules. Leaves and inner nodes use different prefixes.
- `log.py`: an append-only log. `receipt(i)` returns the entry, its proof and
  the signed tree head. `verify_receipt` checks all of it with no server access.
- `api.py`: a small FastAPI service (`POST /entries`, `GET /tree-head`,
  `GET /receipts/{i}`).

```python
from custody import AccessLog, verify_receipt

log = AccessLog()
log.append("dr-lee", "opened", "ct-chest")
assert verify_receipt(log.receipt(0))
```

## Threat model

Protects against: a server quietly editing, reordering or deleting past entries
after it has published a tree head.

Does not (yet) protect against: a server showing different logs to different
people. That needs consistency proofs and outside witnesses, which are on the
roadmap. It also does not protect the images themselves or decide who may view
them.

## Run it

```
pip install -e ".[dev]"
pytest
pip install -e ".[api]" && uvicorn custody.api:app
```

## Roadmap

- Consistency proofs between tree heads
- Identifier detector for report text, trained on synthetic reports and
  benchmarked for accuracy and energy use
- Re-identification risk meter for a share
