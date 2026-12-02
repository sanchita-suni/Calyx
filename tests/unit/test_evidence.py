import os
import time

import pytest
from fastapi.testclient import TestClient

from services.evidence_vault import EvidenceVault, TOKEN_RE


@pytest.fixture
def client_and_vault(tmp_path, monkeypatch):
    import main
    vault = EvidenceVault(str(tmp_path))
    monkeypatch.setattr(main, "vault", vault)
    (tmp_path.parent / "secret.txt").write_text("do not serve")
    return TestClient(main.app), vault, tmp_path


def test_report_name_is_an_unguessable_token(tmp_path):
    vault = EvidenceVault(str(tmp_path))
    token = vault.generate_pdf([{"role": "user", "content": "help"}], user_name="Riya")
    assert TOKEN_RE.fullmatch(token)
    assert os.listdir(tmp_path) == [token + ".pdf"]


def test_download_serves_only_valid_tokens(client_and_vault):
    client, vault, _ = client_and_vault
    token = vault.generate_pdf([{"role": "user", "content": "help"}], user_name="Riya")
    ok = client.get(f"/download/{token}")
    assert ok.status_code == 200 and ok.headers["content-type"] == "application/pdf"
    assert ok.content.startswith(b"%PDF")


@pytest.mark.parametrize("bad", [
    "..%5Csecret.txt", "..%2Fsecret.txt", "..%5C..%5Cbackend%5C.env", "%2e%2e%5csecret.txt",
    "evidence_20251201_120000.pdf", "A" * 21, "A" * 23, "AAAAAAAAAAAAAAAAAAAAA.", "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
])
def test_download_rejects_everything_else(client_and_vault, bad):
    client, _, _ = client_and_vault
    r = client.get(f"/download/{bad}")
    assert r.status_code == 404
    assert b"do not serve" not in r.content


def test_unknown_token_is_404(client_and_vault):
    client, _, _ = client_and_vault
    assert client.get("/download/" + "A" * 22).status_code == 404


def test_static_folder_is_not_mounted(client_and_vault):
    client, vault, _ = client_and_vault
    token = vault.generate_pdf([], user_name="Riya")
    assert client.get(f"/static/{token}.pdf").status_code == 404


def test_sweep_removes_reports_older_than_a_day(tmp_path):
    vault = EvidenceVault(str(tmp_path))
    old = vault.generate_pdf([], user_name="Riya")
    new = vault.generate_pdf([], user_name="Riya")
    day_ago = time.time() - 25 * 3600
    os.utime(os.path.join(tmp_path, old + ".pdf"), (day_ago, day_ago))
    assert vault.sweep() == 1
    assert vault.path_for(old) is None and vault.path_for(new) is not None
