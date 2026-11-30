import pytest

from custody import sharing


def test_provider_event_reconciles_grant_on_replay(tmp_path, monkeypatch):
    monkeypatch.setenv("CUSTODY_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(sharing.time, "time", lambda: 100)

    grant = sharing.create_share("Demo study", "image/png", b"synthetic")
    share_id = grant["id"]
    assert sharing.route_provider_event("clinic-a-001", share_id)["state"] == "ready"
    assert sharing.revoke_share(share_id)
    assert sharing.route_provider_event("clinic-a-001", share_id)["state"] == "blocked"
    assert len(sharing.workflow_runs()) == 1

    missing = "0" * 32
    with pytest.raises(ValueError, match="different share"):
        sharing.route_provider_event("clinic-a-001", missing)
    assert sharing.route_provider_event("clinic-a-002", missing)["state"] == "needs-review"
    assert {run["state"] for run in sharing.workflow_runs()} == {"blocked", "needs-review"}


def test_expired_grant_denies_image_and_blocks_routing(tmp_path, monkeypatch):
    monkeypatch.setenv("CUSTODY_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(sharing.time, "time", lambda: 100)
    grant = sharing.create_share("Demo study", "image/png", b"synthetic")
    monkeypatch.setattr(sharing.time, "time", lambda: grant["expires_at"])
    assert sharing.open_share(grant["id"], grant["token"]) is None
    assert sharing.route_provider_event("clinic-a-003", grant["id"])["state"] == "blocked"
