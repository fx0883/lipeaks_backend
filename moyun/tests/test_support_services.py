from unittest.mock import patch
import pytest
from django.core import mail
from moyun.models import HanziEntry, ReadingWork
from moyun.services.mailer import send_magic_link_email
from moyun.services.publish_validator import validate_hanzi_for_publish, validate_work_for_publish
from moyun.services.revalidate import post_revalidate_webhook
from tenants.models import Tenant


@pytest.mark.django_db
def test_publish_validator_enforces_mengxue_cultural_note_and_badge_note(tmp_path):
    tenant = Tenant.objects.create(name="MOYUN", code="moyun")
    work = ReadingWork.objects.create(
        tenant=tenant,
        channel="mengxue",
        series_slug="san-zi-jing",
        slug="szj-01",
        title_hans="人之初",
        title_hant="人之初",
        lines_json=[
            {
                "line_index": 0,
                "chars": [
                    {"hans": "人", "hant": "人", "pinyin": "rén", "zhuyin": "ㄖㄣˊ", "badge": "rhyme", "badge_note_en": ""},
                ],
            }
        ],
        literal_translation_json=[{"zh": "人", "en": "person"}],
        modern_translation_en="At birth...",
        cultural_story_json={"en": "Story"},
        cultural_note_json={},
        faq_json=[{"q": "Q", "a": "A"}],
    )
    errors = validate_work_for_publish(work)
    assert any("cultural_note_json" in e for e in errors)
    assert any("badge_note_en" in e for e in errors)
    assert any("pdf_hans_letter_path" in e for e in errors)

    entry = HanziEntry.objects.create(
        tenant=tenant,
        codepoint_hex="ZZZZ",
        char_hans="道",
        char_hant="道",
        etymology_json={"shuowen": "text", "verified": False},
    )
    h_errors = validate_hanzi_for_publish(entry)
    assert any("codepoint_hex" in e for e in h_errors)
    assert any("verified" in e for e in h_errors)


def test_post_revalidate_webhook_uses_trailing_slash_and_secret():
    with patch("moyun.services.revalidate.requests.post") as mock_post:
        mock_post.return_value.status_code = 200
        mock_post.return_value.raise_for_status.return_value = None
        post_revalidate_webhook(["moyun:works"])
        args, kwargs = mock_post.call_args
        assert args[0].endswith("/api/revalidate/")
        assert kwargs["json"] == {"tags": ["moyun:works"]}
        assert "X-Moyun-Revalidate-Secret" in kwargs["headers"]


@pytest.mark.django_db
def test_mailer_sends_magic_link_with_post_confirm_url(django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        send_magic_link_email("reader@example.com", "RAWTOK", "/account/")
    assert len(mail.outbox) == 1
    assert "/auth/verify/?token=RAWTOK" in mail.outbox[0].body
