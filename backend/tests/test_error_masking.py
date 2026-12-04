"""Errors must never leak secrets: exception text is masked before logging/auditing,
and 422 validation responses must not echo submitted values back to the client."""
from app.core.redact import mask_sensitive


def test_mask_sensitive_scrubs_secrets_and_keeps_context():
    paystack_key = "sk_" + "live_4eC39HqLyjWDarjtT1zdp7dc"     # built at runtime: no key-shaped literal in the repo
    s = mask_sensitive(
        "connect postgres://dbuser:s3cretPw@db.internal:5432/app failed; "
        "password=hunter2 token=abc123def Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJVadQssw5c "
        f"key {paystack_key} at /Users/alexyeboahjunior/app/main.py")
    for leaked in ("s3cretPw", "hunter2", "abc123def", "eyJhbGciOiJIUzI1NiJ9", "sk_" + "live_4eC39", "alexyeboahjunior"):
        assert leaked not in s
    assert "postgres://" in s and "main.py" in s          # context survives


def test_mask_sensitive_handles_none_and_plain_text():
    assert mask_sensitive(None) == "None"
    assert mask_sensitive("Vendor not found.") == "Vendor not found."


def test_validation_errors_mask_input_values(client):
    r = client.post("/api/auth/login", json={"email": 123456789, "password": {"nested": "supersecretpw"}})
    assert r.status_code == 422
    errors = r.json()["detail"]
    assert errors and all(e.get("input") == "***" for e in errors)
    assert "supersecretpw" not in r.text and "123456789" not in r.text
