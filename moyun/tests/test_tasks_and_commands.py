import json
from datetime import timedelta
import pytest
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone
from common.models import Config
from menus.models import Menu
from moyun.models import (
    DailyPoemCard,
    GuideArticle,
    HanziEntry,
    PresetWordlist,
    ReadingWork,
    SamplePackRequest,
    WorksheetUploadSession,
)
from moyun.tasks import (
    cleanup_expired_sample_packs,
    cleanup_stale_staging,
)
from tenants.models import Tenant
from users.models import Member


@pytest.mark.django_db
def test_init_moyun_idempotent_and_merges_super_admin_menu():
    Config.objects.create(
        name="Super Admin Menu",
        key="super_admin_menu",
        type="menu",
        is_active=True,
        value=[{"path": "/welcome", "name": "Welcome", "meta": {"title": "Home"}}],
    )
    call_command("init_moyun")
    call_command("init_moyun")
    tenant = Tenant.objects.get(code="moyun")
    assert tenant.quota.max_users == 1000000
    assert tenant.quota.max_storage_mb == 102400
    assert Menu.objects.filter(code="moyun_root").count() == 1
    assert Menu.objects.get(code="moyun_root").component == "/src/layout/index.vue"
    assert Menu.objects.get(code="moyun_works").component == "/src/views/moyun/works/index.vue"
    assert Menu.objects.get(code="moyun_works_editor").show_link is False
    cfg = Config.objects.get(key="super_admin_menu")
    moyun_nodes = [n for n in cfg.value if n.get("path") == "/moyun"]
    assert len(moyun_nodes) == 1


@pytest.mark.django_db
def test_seed_moyun_demo_and_cleanup_tasks(tmp_path):
    with override_settings(
        MEDIA_ROOT=str(tmp_path / "pub"),
        MOYUN_PRIVATE_MEDIA_ROOT=str(tmp_path / "priv"),
        MOYUN_ALLOW_PILLOW_PDF_FALLBACK=True,
    ):
        call_command("init_moyun")
        call_command("seed_moyun_demo")
        assert ReadingWork.objects.filter(channel="poetry", status="published").count() >= 5
        assert ReadingWork.objects.filter(channel="mengxue", status="published").count() >= 2
        assert HanziEntry.objects.filter(status="published").count() >= 5
        assert GuideArticle.objects.filter(status="published").count() >= 3
        today = timezone.now().date()
        assert DailyPoemCard.objects.filter(display_date__lt=today, status="published").exists()
        assert DailyPoemCard.objects.filter(display_date=today, status="published").exists()
        assert DailyPoemCard.objects.filter(display_date__gt=today, status="published").exists()
        assert DailyPoemCard.objects.filter(display_date__gt=today, status="draft").exists()
        assert PresetWordlist.objects.filter(unique_char_count__gt=500).exists()
        assert PresetWordlist.objects.filter(is_available=False).exclude(unavailable_reason="").exists()

        # Import corpus defaults to draft
        corpus_file = tmp_path / "corpus.json"
        corpus_file.write_text(json.dumps({"works": [{"channel": "poetry", "slug": "draft-imp", "title_hans": "题西林壁"}]}), encoding="utf-8")
        call_command("import_moyun_corpus", f"--source={corpus_file}")
        assert ReadingWork.objects.get(slug="draft-imp").status == "draft"

        # Cleanup stale staging + expired sample pack
        tenant = Tenant.objects.get(code="moyun")
        m = Member.objects.create(tenant=tenant, username="m_t1", email="t1@example.com")
        sess = WorksheetUploadSession.objects.create(
            tenant=tenant, member=m, export_mode="normal", name="stale", layout="a4",
            idempotency_key="stale-1", status="staging", expires_at=timezone.now() - timedelta(hours=1),
        )
        assert cleanup_stale_staging() >= 1
        sess.refresh_from_db()
        assert sess.status == "aborted"

        w = ReadingWork.objects.filter(channel="poetry").first()
        sp = SamplePackRequest.objects.create(
            tenant=tenant, work=w, email="sp@example.com", pack_name="Old",
            status="confirmed", confirm_token_hash="a" * 64, download_token_hash="b" * 64,
            confirm_expires_at=timezone.now() - timedelta(days=10),
            download_expires_at=timezone.now() - timedelta(days=1),
        )
        assert cleanup_expired_sample_packs() >= 1
        sp.refresh_from_db()
        assert sp.status == "expired"
