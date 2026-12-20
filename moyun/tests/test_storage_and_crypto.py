import errno
import os
from unittest.mock import patch
import pytest
from django.test import override_settings
from moyun.services.crypto import (
    decrypt_token,
    encrypt_token,
    hmac_token_hash,
    mask_email,
    validate_safe_next_path,
)
from moyun.services.storage import (
    build_private_file_response,
    resolve_private_path,
    safe_atomic_move,
    sanitize_download_filename,
    verify_pdf_magic,
)


def test_validate_safe_next_path():
    assert validate_safe_next_path("/account/worksheets/") == "/account/worksheets/"
    assert validate_safe_next_path("/tools/worksheet-studio/?reedit=abc") == "/tools/worksheet-studio/?reedit=abc"
    assert validate_safe_next_path("//evil.com") == "/account/"
    assert validate_safe_next_path("https://evil.com/x") == "/account/"
    assert validate_safe_next_path("javascript:alert(1)") == "/account/"
    assert validate_safe_next_path("/a\\b") == "/account/"
    assert validate_safe_next_path("/" + "a" * 250) == "/account/"


def test_hmac_hash_and_mask_email():
    h1 = hmac_token_hash("abc")
    h2 = hmac_token_hash("abc")
    assert h1 == h2 and len(h1) == 64
    enc = encrypt_token("dl_raw_tok_123")
    assert enc != "dl_raw_tok_123"
    assert decrypt_token(enc) == "dl_raw_tok_123"
    assert mask_email("reader@example.com") == "r***@example.com"


def test_resolve_private_path_blocks_traversal_and_symlink(tmp_path):
    root = tmp_path / "priv"
    root.mkdir()
    good = root / "worksheets" / "a.pdf"
    good.parent.mkdir(parents=True)
    good.write_bytes(b"%PDF-1.7 test")

    sibling = tmp_path / "priv_evil"
    sibling.mkdir()
    evil = sibling / "secret.pdf"
    evil.write_bytes(b"%PDF-1.7 evil")

    link = root / "link.pdf"
    os.symlink(str(evil), str(link))

    with override_settings(MOYUN_PRIVATE_MEDIA_ROOT=str(root)):
        assert resolve_private_path("worksheets/a.pdf") == os.path.realpath(str(good))
        with pytest.raises(ValueError):
            resolve_private_path("../priv_evil/secret.pdf")
        with pytest.raises(ValueError):
            resolve_private_path("link.pdf")


def test_safe_atomic_move_handles_exdev(tmp_path):
    src = tmp_path / "src.pdf"
    dst = tmp_path / "nested" / "dst.pdf"
    src.write_bytes(b"%PDF-1.7 payload")

    real_replace = os.replace

    def raise_exdev(a, b):
        if a == str(src):
            raise OSError(errno.EXDEV, "Cross-device link")
        return real_replace(a, b)

    with patch("os.replace", side_effect=raise_exdev):
        safe_atomic_move(str(src), str(dst))
    assert not src.exists()
    assert dst.read_bytes() == b"%PDF-1.7 payload"
    assert verify_pdf_magic(str(dst)) is True
    assert real_replace is os.replace


def test_build_private_file_response_accel_and_fallback(tmp_path):
    root = tmp_path / "priv"
    f = root / "exports" / "1" / "中文 文件.pdf"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"%PDF-1.7 ok")

    with override_settings(MOYUN_PRIVATE_MEDIA_ROOT=str(root), MOYUN_USE_ACCEL_REDIRECT=True):
        resp = build_private_file_response("exports/1/中文 文件.pdf", "中文 文件.pdf", "application/pdf")
        assert resp.status_code == 200
        assert resp["X-Accel-Redirect"].startswith("/internal-media/moyun-private/exports/1/")
        assert "%E4%B8%AD%E6%96%87" in resp["X-Accel-Redirect"]
        assert "filename*=" in resp["Content-Disposition"]

    with override_settings(MOYUN_PRIVATE_MEDIA_ROOT=str(root), MOYUN_USE_ACCEL_REDIRECT=False):
        resp2 = build_private_file_response("exports/1/中文 文件.pdf", "中文 文件.pdf", "application/pdf")
        assert resp2.status_code == 200
        assert "X-Accel-Redirect" not in resp2
        assert b"".join(resp2.streaming_content) == b"%PDF-1.7 ok"


def test_sanitize_download_filename():
    assert sanitize_download_filename("../../bad:name?.pdf") == "bad_name_.pdf"
