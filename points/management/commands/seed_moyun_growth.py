"""
Idempotently configure the full Growth, Level, Entitlement, App-Scoped VIP,
Achievement, Points Rule, Check-in, and Server-Hosted Badge PNG assets for
MOYUN Web (resolved dynamically via `settings.MOYUN_TENANT_CODE` and `settings.MOYUN_APP_CODE`).

Usage:
    python manage.py seed_moyun_growth
    python manage.py seed_moyun_growth --with-demo-users
"""
import math
import os
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from PIL import Image, ImageDraw, ImageFont

from applications.models import Application
from points.models import (
    AppAchievementDefinition,
    AppFeatureDefinition,
    AppGrowthConfig,
    ApplicationUserLevel,
    AppLevelEntitlement,
    AppPointsRule,
    AppUserPointsAccount,
    CheckinConfig,
    MemberAppAchievement,
    MemberAppEntitlementGrant,
    MemberAppQuotaUsage,
    MemberAppResourceAccess,
    PointsBehaviorEvent,
    TenantUserPoints,
    TenantUserProfile,
    TenantUserTypeTag,
    UserCheckinRecord,
    UserCheckinStreak,
    UserTypeTag,
)
from points.services.growth_clock import AppGrowthClock
from points.services.vip_service import VipExpirationService
from tenants.models import Tenant
from users.models import Member

FONT_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/Songti.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
]


def _load_cjk_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in FONT_CANDIDATES:
        if os.path.isfile(path):
            # Songti.ttc index 1 is usually Songti SC Bold; fallback to 0
            for idx in (1, 0):
                try:
                    return ImageFont.truetype(path, size=size, index=idx)
                except OSError:
                    continue
    return ImageFont.load_default()


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _shade(rgb: tuple[int, int, int], factor: float) -> tuple[int, int, int]:
    return tuple(max(0, min(255, int(c * factor))) for c in rgb)  # type: ignore[return-value]


def _render_medallion_png(
    dest_path: str,
    glyph: str,
    base_hex: str,
    rim_hex: str,
    glyph_hex: str = "#FBF8F1",
    *,
    is_vip: bool = False,
) -> None:
    """Render a crisp 256x256 RGBA transparent Oriental seal/medallion PNG (supersampled from 512px)."""
    S = 512
    cx, cy = S // 2, S // 2
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    base = _hex_to_rgb(base_hex)
    rim = _hex_to_rgb(rim_hex)
    glyph_rgb = _hex_to_rgb(glyph_hex)
    dark_base = _shade(base, 0.58)
    light_base = _shade(base, 1.25)

    # Soft outer shadow halo
    draw.ellipse((24, 30, S - 24, S - 18), fill=(24, 26, 24, 48))

    # Outer metallic rim
    draw.ellipse((28, 28, S - 28, S - 28), fill=(*rim, 255))
    draw.ellipse((34, 34, S - 34, S - 34), outline=(*_shade(rim, 1.18), 255), width=4)

    # Recessed dark ring separator
    draw.ellipse((50, 50, S - 50, S - 50), fill=(*dark_base, 255))

    # Inner enamel disc with radial layered lighting
    inner_r = 194
    steps = 18
    for i in range(steps):
        t = i / (steps - 1)
        r = int(inner_r * (1.0 - t * 0.85))
        mix = tuple(
            max(0, min(255, int(dark_base[c] * (1 - t) + light_base[c] * t)))
            for c in range(3)
        )
        # Shift center slightly up-left for subtle top lighting
        ox = int(-t * 28)
        oy = int(-t * 36)
        draw.ellipse((cx - r + ox, cy - r + oy, cx + r + ox, cy + r + oy), fill=(*mix, 255))

    # Engraved inner ring
    draw.ellipse((74, 74, S - 74, S - 74), outline=(*rim, 215), width=6)

    # 8 subtle engraved rim accents (or 12 for VIP crest)
    dot_count = 12 if is_vip else 8
    dot_radius = 192 if is_vip else 196
    for i in range(dot_count):
        angle = (2 * math.pi * i) / dot_count - math.pi / 2
        dx = cx + math.cos(angle) * dot_radius
        dy = cy + math.sin(angle) * dot_radius
        dr = 6 if (is_vip and i % 3 == 0) else 4
        draw.ellipse((dx - dr, dy - dr, dx + dr, dy + dr), fill=(251, 248, 241, 220))

    # Fine seal corner brackets inside disc for traditional bookplate charm
    if is_vip:
        # VIP laurel diamond top crown ornament
        pts = [(cx, 92), (cx + 22, 114), (cx, 128), (cx - 22, 114)]
        draw.polygon(pts, fill=(*rim, 255))
        draw.line((cx - 56, 114, cx - 28, 114), fill=(*rim, 220), width=4)
        draw.line((cx + 28, 114, cx + 56, 114), fill=(*rim, 220), width=4)

    # Centered bold CJK character with subtle engraved drop shadow
    font_size = 200 if not is_vip else 176
    font = _load_cjk_font(font_size)
    bbox = draw.textbbox((0, 0), glyph, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    ty_offset = -18 if is_vip else -4
    tx = cx - tw / 2 - bbox[0]
    ty = cy - th / 2 - bbox[1] + ty_offset
    draw.text((tx + 4, ty + 6), glyph, font=font, fill=(18, 20, 18, 110))
    draw.text((tx, ty), glyph, font=font, fill=(*glyph_rgb, 255))

    # Optional crisp VIP ribbon pill at bottom of imperial crest
    if is_vip:
        rx0, ry0, rx1, ry1 = cx - 78, cy + 106, cx + 78, cy + 158
        draw.rounded_rectangle((rx0, ry0, rx1, ry1), radius=24, fill=(*rim, 255), outline=(251, 248, 241, 230), width=4)
        vfont = _load_cjk_font(34)
        vtext = "VIP"
        vbb = draw.textbbox((0, 0), vtext, font=vfont)
        vw, vh = vbb[2] - vbb[0], vbb[3] - vbb[1]
        draw.text(
            (cx - vw / 2 - vbb[0], (ry0 + ry1) / 2 - vh / 2 - vbb[1]),
            vtext,
            font=vfont,
            fill=(*dark_base, 255),
        )

    out = img.resize((256, 256), Image.Resampling.LANCZOS)
    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    out.save(dest_path, format="PNG", optimize=True)


BADGE_ASSETS = [
    ("ach_first_read.png", "卷", "#1F446E", "#D4B16A", False),
    ("ach_read_5.png", "诗", "#4A6355", "#E5D6B5", False),
    ("ach_read_10.png", "博", "#9A6B16", "#F3DCA2", False),
    ("ach_streak_3.png", "晨", "#B83B28", "#EED6AE", False),
    ("ach_streak_7.png", "香", "#8F2D1E", "#E6BE68", False),
    ("ach_char_practice.png", "墨", "#262B2E", "#CBD1D4", False),
    ("ach_course_pass.png", "学", "#2B5B5E", "#DFC07C", False),
    ("ach_stratagem_first_clear.png", "谋", "#6B4C1E", "#E5C585", False),
    ("ach_stratagem_wave1a.png", "策", "#1D4B6A", "#E5C585", False),
    ("ach_stratagem_set_master.png", "帅", "#A32F13", "#F0C869", False),
    ("vip_moyun_scholar.png", "雅", "#B83B28", "#F0C869", True),
    ("vip_moyun_patron.png", "玺", "#8C5D0E", "#F5D783", True),
]


def _generate_moyun_badges() -> list[str]:
    target_dir = os.path.join(settings.MEDIA_ROOT, "application", "images", "moyun")
    os.makedirs(target_dir, exist_ok=True)
    generated = []
    for filename, glyph, base_hex, rim_hex, is_vip in BADGE_ASSETS:
        full_path = os.path.join(target_dir, filename)
        _render_medallion_png(full_path, glyph, base_hex, rim_hex, is_vip=is_vip)
        generated.append(f"application/images/moyun/{filename}")
    return generated


def _record_demo_ledger(
    *,
    profile: TenantUserProfile,
    account: AppUserPointsAccount,
    tenant: Tenant,
    application: Application,
    member: Member,
    delta: int,
    balance_before: int,
    reason: str,
    category: str = "behavior",
    subcategory: str = "",
    point_type: str = "earn",
    created_at=None,
):
    rec = TenantUserPoints.objects.create(
        tenant_user_profile=profile,
        tenant=tenant,
        member=member,
        application=application,
        app_account=account,
        balance_scope="app",
        point_type=point_type,
        category=category,
        subcategory=subcategory,
        points=delta,
        balance_before=balance_before,
        balance_after=balance_before + delta,
        operation_reason=reason,
        source_type="system",
        status="active",
        earned_at=created_at or timezone.now(),
    )
    if created_at is not None:
        TenantUserPoints.objects.filter(pk=rec.pk).update(created_at=created_at)
    return rec


def _reset_member_app_growth(tenant: Tenant, app: Application, member: Member):
    MemberAppEntitlementGrant.objects.filter(tenant=tenant, application=app, member=member).delete()
    MemberAppAchievement.objects.filter(tenant=tenant, application=app, member=member).delete()
    MemberAppQuotaUsage.objects.filter(tenant=tenant, application=app, member=member).delete()
    MemberAppResourceAccess.objects.filter(tenant=tenant, application=app, member=member).delete()
    PointsBehaviorEvent.objects.filter(tenant=tenant, application=app, member=member).delete()
    TenantUserTypeTag.objects.filter(tenant=tenant, application=app, member=member).delete()
    TenantUserPoints.objects.filter(tenant=tenant, application=app, member=member).delete()
    UserCheckinRecord.objects.filter(tenant=tenant, scope_key=f"app:{app.id}", member=member).delete()
    UserCheckinStreak.objects.filter(tenant=tenant, scope_key=f"app:{app.id}", member=member).delete()


class Command(BaseCommand):
    help = "为墨韵文心动态解析租户与应用 (默认 code=moyun / moyun_web)，生成勋章 PNG 并幂等配置全套成长/权益/VIP/成就/积分/签到体系"

    def add_arguments(self, parser):
        parser.add_argument("--tenant-id", type=int, default=None)
        parser.add_argument("--app-id", type=int, default=None)
        parser.add_argument("--with-demo-users", action="store_true")

    def handle(self, *args, **options):
        tenant_id = options["tenant_id"]
        app_id = options["app_id"]
        with_demo_users = options["with_demo_users"]

        if tenant_id is not None:
            tenant = Tenant.objects.filter(id=tenant_id).first()
        else:
            tenant = Tenant.objects.filter(code=settings.MOYUN_TENANT_CODE, is_deleted=False).first()
        if not tenant:
            raise CommandError(
                f"未找到 MOYUN 租户 (tenant_id={tenant_id}, code={settings.MOYUN_TENANT_CODE})"
            )

        if app_id is not None:
            app = Application.original_objects.filter(id=app_id, tenant=tenant).first()
        else:
            app = Application.original_objects.filter(
                tenant=tenant, code=settings.MOYUN_APP_CODE, is_deleted=False
            ).first()
        if not app:
            raise CommandError(
                f"未找到 MOYUN 应用 (tenant_id={tenant.id}, app_id={app_id}, code={settings.MOYUN_APP_CODE})"
            )
        self.stdout.write(
            f"目标租户/应用: tenant_id={tenant.id} ({tenant.code}), application_id={app.id} ({app.code})"
        )

        badges = _generate_moyun_badges()
        self.stdout.write(self.style.SUCCESS(f"已生成 {len(badges)} 张服务端勋章 PNG 到 media/application/images/moyun/"))

        with transaction.atomic():
            # 1. AppGrowthConfig
            cfg, _ = AppGrowthConfig.objects.update_or_create(
                application=app,
                defaults={
                    "tenant": tenant,
                    "is_growth_enabled": True,
                    "blueprint_code": "moyun_editorial_v1",
                    "timezone": "Asia/Shanghai",
                    "level_calc_mode": "total_points",
                    "allow_auto_downgrade": False,
                    "accept_tenant_vip_tags": False,
                },
            )

            # 2. AppFeatureDefinition (5)
            features_spec = [
                {
                    "feature_code": "daily_article_read",
                    "feature_name": "每日精读配额",
                    "category": "content",
                    "feature_type": "quota",
                    "description": "每日解锁诗词与蒙学精读全文的篇数上限（已解锁篇目复读不扣次）",
                    "default_enabled": True,
                    "default_quota_limit": 3,
                    "default_quota_period": "daily",
                    "upgrade_hint_template": "今日免费精读篇数已用完（Lv1 每日 3 篇），完成每日签到或阅读打卡升至 Lv2 进阶秀才（15 篇/天），或开通墨韵学堂 VIP 畅读无限篇。",
                    "sort_order": 1,
                },
                {
                    "feature_code": "article_commentary",
                    "feature_name": "名师音频精讲与伴学解析",
                    "category": "content",
                    "feature_type": "boolean",
                    "description": "解锁诗词名师逐句音频精讲与蒙学伴学精讲章节",
                    "default_enabled": False,
                    "default_quota_limit": None,
                    "default_quota_period": "none",
                    "upgrade_hint_template": "名师音频精讲需达到 Lv2「进阶秀才」(100 积分) 或开通「墨韵学堂 VIP」立即解锁。",
                    "sort_order": 2,
                },
                {
                    "feature_code": "study_pdf_export",
                    "feature_name": "课后讲义与字帖 PDF 导出",
                    "category": "media",
                    "feature_type": "quota",
                    "description": "每月可下载高清排版讲义与练习 PDF 的次数",
                    "default_enabled": False,
                    "default_quota_limit": 0,
                    "default_quota_period": "monthly",
                    "upgrade_hint_template": "升级至 Lv2「进阶秀才」每月享 5 次高清 PDF 讲义下载，开通「墨韵学堂 VIP」享无限次导出。",
                    "sort_order": 3,
                },
                {
                    "feature_code": "worksheet_cloud_save",
                    "feature_name": "字帖工坊云端存档配额",
                    "category": "capability",
                    "feature_type": "quota",
                    "description": "每月可保存到云端字帖历史档案的份数",
                    "default_enabled": True,
                    "default_quota_limit": 5,
                    "default_quota_period": "monthly",
                    "upgrade_hint_template": "本月云端字帖存档配额已满，升级 Lv2/Lv3 或开通 VIP 可扩充容量。",
                    "sort_order": 4,
                },
                {
                    "feature_code": "academic_extension",
                    "feature_name": "学术延伸与音韵版本考证",
                    "category": "content",
                    "feature_type": "boolean",
                    "description": "解锁诗词古音音韵、异文考证及参考文献延伸模块",
                    "default_enabled": False,
                    "default_quota_limit": None,
                    "default_quota_period": "none",
                    "upgrade_hint_template": "学术延伸与音韵版本考证需达到 Lv2「进阶秀才」或开通 VIP 解锁。",
                    "sort_order": 5,
                },
            ]
            feat_map: dict[str, AppFeatureDefinition] = {}
            for spec in features_spec:
                code = spec.pop("feature_code")
                obj, _ = AppFeatureDefinition.objects.update_or_create(
                    tenant=tenant,
                    application=app,
                    feature_code=code,
                    defaults={**spec, "is_active": True, "is_visible_to_member": True},
                )
                feat_map[code] = obj

            # 3. ApplicationUserLevel (4)
            levels_spec = [
                ("LV1", "初学童生", 1, 0, 99, "#7A6A58", "1.00", "application/images/level_bronze.png", True, "每日精读 3 篇，云端字帖存档 5 次/月"),
                ("LV2", "进阶秀才", 2, 100, 499, "#1F446E", "1.20", "application/images/level_silver.png", False, "解锁名师音频精讲与学术延伸，每日精读 15 篇，每月 5 次 PDF 导出"),
                ("LV3", "博学举人", 3, 500, 1499, "#B83B28", "1.50", "application/images/level_gold.png", False, "无限精读、全量精讲、每月 30 次 PDF 导出、无限云端存档"),
                ("LV4", "翰林学士", 4, 1500, None, "#9A6B16", "2.00", "application/images/level_crown.png", False, "全站全部能力无上限畅享，2.0x 积分倍率"),
            ]
            lvl_map: dict[str, ApplicationUserLevel] = {}
            for code, name, order, min_p, max_p, color, mult, icon, is_def, desc in levels_spec:
                obj, _ = ApplicationUserLevel.objects.update_or_create(
                    application=app,
                    level_code=code,
                    defaults={
                        "tenant": tenant,
                        "level_name": name,
                        "level_order": order,
                        "min_points": min_p,
                        "max_points": max_p,
                        "level_color": color,
                        "points_multiplier": Decimal(mult),
                        "icon": icon,
                        "level_description": desc,
                        "is_default": is_def,
                        "is_active": True,
                        "allow_auto_downgrade": False,
                    },
                )
                lvl_map[code] = obj

            # 4. AppLevelEntitlement Matrix (4 x 5 = 20)
            matrix = [
                # LV1
                ("LV1", "daily_article_read", True, 3, "daily"),
                ("LV1", "article_commentary", False, None, "none"),
                ("LV1", "study_pdf_export", False, 0, "monthly"),
                ("LV1", "worksheet_cloud_save", True, 5, "monthly"),
                ("LV1", "academic_extension", False, None, "none"),
                # LV2
                ("LV2", "daily_article_read", True, 15, "daily"),
                ("LV2", "article_commentary", True, None, "none"),
                ("LV2", "study_pdf_export", True, 5, "monthly"),
                ("LV2", "worksheet_cloud_save", True, 20, "monthly"),
                ("LV2", "academic_extension", True, None, "none"),
                # LV3
                ("LV3", "daily_article_read", True, -1, "daily"),
                ("LV3", "article_commentary", True, None, "none"),
                ("LV3", "study_pdf_export", True, 30, "monthly"),
                ("LV3", "worksheet_cloud_save", True, -1, "monthly"),
                ("LV3", "academic_extension", True, None, "none"),
                # LV4
                ("LV4", "daily_article_read", True, -1, "daily"),
                ("LV4", "article_commentary", True, None, "none"),
                ("LV4", "study_pdf_export", True, -1, "monthly"),
                ("LV4", "worksheet_cloud_save", True, -1, "monthly"),
                ("LV4", "academic_extension", True, None, "none"),
            ]
            for lcode, fcode, enabled, q_limit, q_period in matrix:
                AppLevelEntitlement.objects.update_or_create(
                    level=lvl_map[lcode],
                    feature=feat_map[fcode],
                    defaults={
                        "tenant": tenant,
                        "application": app,
                        "is_enabled": enabled,
                        "quota_limit": q_limit,
                        "quota_period": q_period,
                    },
                )

            # 5. App-scoped VIP Tags (2)
            scope_key = f"t{tenant.id}:a{app.id}"
            full_unlimited_grants = [
                {"feature_code": "daily_article_read", "is_enabled": True, "quota_limit": -1, "quota_period": "daily"},
                {"feature_code": "article_commentary", "is_enabled": True},
                {"feature_code": "study_pdf_export", "is_enabled": True, "quota_limit": -1, "quota_period": "monthly"},
                {"feature_code": "worksheet_cloud_save", "is_enabled": True, "quota_limit": -1, "quota_period": "monthly"},
                {"feature_code": "academic_extension", "is_enabled": True},
            ]
            vip_tag, _ = UserTypeTag.objects.update_or_create(
                scope_key=scope_key,
                tag_code="MOYUN_VIP",
                defaults={
                    "tenant": tenant,
                    "application": app,
                    "tag_name": "墨韵学堂 VIP",
                    "tag_type": "vip",
                    "tag_color": "#B83B28",
                    "tag_icon": "application/images/moyun/vip_moyun_scholar.png",
                    "tag_description": "畅读全站诗词蒙学、解锁名师音频精讲与学术延伸、无限导出高清 PDF 与云端字帖存档，享 1.5x 积分加成。",
                    "tag_level": 10,
                    "default_duration_days": 30,
                    "requires_payment": True,
                    "points_multiplier": Decimal("1.50"),
                    "feature_grants_json": full_unlimited_grants,
                    "is_active": True,
                    "is_assignable": True,
                },
            )
            UserTypeTag.objects.update_or_create(
                scope_key=scope_key,
                tag_code="MOYUN_PATRON",
                defaults={
                    "tenant": tenant,
                    "application": app,
                    "tag_name": "墨韵典藏年卡",
                    "tag_type": "vip",
                    "tag_color": "#9A6B16",
                    "tag_icon": "application/images/moyun/vip_moyun_patron.png",
                    "tag_description": "年度典藏赞助会员，全部内容与工坊导出无限制，尊享 2.0x 成长积分倍率。",
                    "tag_level": 20,
                    "default_duration_days": 365,
                    "requires_payment": True,
                    "points_multiplier": Decimal("2.00"),
                    "feature_grants_json": full_unlimited_grants,
                    "is_active": True,
                    "is_assignable": True,
                },
            )

            # 6. AppAchievementDefinition (7)
            achievements_spec = [
                ("FIRST_READ", "开卷有益", "首次打卡读完 1 篇诗词或蒙学经典", "onboarding", "event_distinct_target", "article_read_complete", 1, 20, "#1F446E", "application/images/moyun/ach_first_read.png", [], 1),
                ("READ_5", "诗书渐进", "累计精读 5 篇不同诗词或蒙学篇目", "mastery", "event_distinct_target", "article_read_complete", 5, 50, "#4A6355", "application/images/moyun/ach_read_5.png", [], 2),
                ("READ_10", "十篇通读", "累计精读 10 篇不同诗词或蒙学篇目", "mastery", "event_distinct_target", "article_read_complete", 10, 100, "#9A6B16", "application/images/moyun/ach_read_10.png", [], 3),
                ("STREAK_3", "三日晨读", "连续完成 3 天每日晨读签到", "habit", "streak_days", "checkin", 3, 30, "#B83B28", "application/images/moyun/ach_streak_3.png", [], 4),
                ("STREAK_7", "七日书香", "连续签到满 7 天，加赠 3 天名师精讲体验", "habit", "streak_days", "checkin", 7, 80, "#8F2D1E", "application/images/moyun/ach_streak_7.png", [{"feature_code": "article_commentary", "grant_mode": "enable", "duration_days": 3}], 5),
                ("CHAR_PRACTICE_5", "初试笔锋", "累计临摹描红 5 个不同汉字", "creation", "event_distinct_target", "char_practice_complete", 5, 30, "#262B2E", "application/images/moyun/ach_char_practice.png", [], 6),
                ("COURSE_QUIZ_PASS", "学有所成", "完成 1 次伴学或课程自测测验", "mastery", "event_count", "course_quiz_complete", 1, 40, "#2B5B5E", "application/images/moyun/ach_course_pass.png", [], 7),
                ("STRATAGEM_FIRST_CLEAR", "初试奇谋", "首次通关 1 计三十六计沙盘微游戏", "mastery", "event_distinct_target", "stratagem_game_cleared", 1, 30, "#6B4C1E", "application/images/moyun/ach_stratagem_first_clear.png", [], 8),
                ("STRATAGEM_WAVE1A_MASTER", "六计初成", "累计通关 6 计三十六计沙盘微游戏", "mastery", "event_distinct_target", "stratagem_game_cleared", 6, 60, "#1D4B6A", "application/images/moyun/ach_stratagem_wave1a.png", [], 9),
                ("STRATAGEM_SET_MASTER", "一策统军", "完整修习并通关同一套全部 6 计", "mastery", "event_distinct_target", "stratagem_set_mastered", 1, 100, "#A32F13", "application/images/moyun/ach_stratagem_set_master.png", [], 10),
            ]
            ach_map: dict[str, AppAchievementDefinition] = {}
            for code, name, desc, cat, rtype, evtype, target, reward, color, icon, grants, sort_order in achievements_spec:
                obj, _ = AppAchievementDefinition.objects.update_or_create(
                    tenant=tenant,
                    application=app,
                    code=code,
                    defaults={
                        "name": name,
                        "description": desc,
                        "category": cat,
                        "rule_type": rtype,
                        "trigger_event_type": evtype,
                        "target_value": target,
                        "reward_points": reward,
                        "badge_color": color,
                        "icon": icon,
                        "entitlement_grants_json": grants,
                        "is_hidden": False,
                        "is_active": True,
                        "sort_order": sort_order,
                    },
                )
                ach_map[code] = obj

            # 7. AppPointsRule (4)
            rules_spec = [
                ("READ_WORK_COMPLETE", "完成单篇精读打卡", "article_read_complete", 15, 10, 150, True, 10),
                ("CHAR_PRACTICE", "临摹单字完成练习", "char_practice_complete", 5, 10, 50, True, 20),
                ("COURSE_QUIZ_PASS", "通过伴学/课程测验", "course_quiz_complete", 25, 5, 125, True, 30),
                ("WORKSHEET_EXPORT", "导出自定义字帖 PDF", "worksheet_exported", 10, 3, 30, False, 40),
                ("STRATAGEM_STUDIED", "完成三十六计 5 步伴学", "stratagem_studied", 20, 6, 120, True, 50),
                ("STRATAGEM_GAME_CLEARED", "通关三十六计沙盘推演", "stratagem_game_cleared", 25, 6, 150, True, 60),
                ("STRATAGEM_SET_MASTERED", "精通三十六计一整套（6 计全通）", "stratagem_set_mastered", 50, 2, 100, True, 70),
            ]
            for rcode, name, evtype, delta, max_day, cap, dedup, prio in rules_spec:
                AppPointsRule.objects.update_or_create(
                    tenant=tenant,
                    application=app,
                    rule_code=rcode,
                    defaults={
                        "name": name,
                        "event_type": evtype,
                        "points_delta": delta,
                        "apply_multiplier": True,
                        "max_times_per_day": max_day,
                        "daily_points_cap": cap,
                        "dedup_by_target": dedup,
                        "priority": prio,
                        "is_active": True,
                    },
                )

            # 8. CheckinConfig
            checkin_ladder = [
                {"day": 1, "points": 10},
                {"day": 2, "points": 15},
                {"day": 3, "points": 20},
                {"day": 4, "points": 25},
                {"day": 5, "points": 30},
                {"day": 6, "points": 40},
                {"day": 7, "points": 60},
            ]
            CheckinConfig.objects.update_or_create(
                tenant=tenant,
                scope_key=f"app:{app.id}",
                defaults={
                    "application": app,
                    "name": "墨韵每日晨读签到",
                    "cycle_days": 7,
                    "cycle_mode": "repeat",
                    "reward_ladder": checkin_ladder,
                    "allow_recheckin": True,
                    "recheckin_cost": 30,
                    "is_active": True,
                },
            )

            cfg_ver = AppGrowthClock.bump_config_version(tenant.id, app.id)
            self.stdout.write(
                self.style.SUCCESS(
                    f"已配置墨韵成长体系: config_id={cfg.id}, is_growth_enabled=True, config_version={cfg_ver}, "
                    f"features={len(feat_map)}, levels={len(lvl_map)}, matrix={len(matrix)}, "
                    f"vip_tags=2, achievements={len(ach_map)}, rules={len(rules_spec)}"
                )
            )

            if with_demo_users:
                self._seed_demo_users(tenant, app, lvl_map, ach_map, vip_tag, checkin_ladder)

    def _seed_demo_users(
        self,
        tenant: Tenant,
        app: Application,
        lvl_map: dict[str, ApplicationUserLevel],
        ach_map: dict[str, AppAchievementDefinition],
        vip_tag: UserTypeTag,
        checkin_ladder: list[dict],
    ):
        quota = tenant.ensure_quota()
        if quota.max_users < 50:
            quota.max_users = 50
            quota.save(update_fields=["max_users"])

        today = AppGrowthClock.today(app)
        now = timezone.now()
        scope_key = f"app:{app.id}"
        demo_password = "MoyunDemo123!"

        demo_specs = [
            {
                "username": "moyun_lv1",
                "email": "moyun_lv1@moyun.demo",
                "nick_name": "童生·林墨",
                "level_code": "LV1",
                "total_points": 35,
                "available_points": 35,
                "spent_points": 0,
                "unlocked": ["FIRST_READ"],
                "in_progress": [("READ_5", 1), ("CHAR_PRACTICE_5", 2)],
                "streak_days": 1,
                "checked_today": False,
                "grant_vip": False,
                "ledgers": [
                    (15, "完成单篇精读打卡《人之初》", "behavior", "READ_WORK_COMPLETE", "earn", now - timedelta(days=1, hours=3)),
                    (20, "解锁成就「开卷有益」", "achievement", "FIRST_READ", "earn", now - timedelta(days=1, hours=3)),
                ],
            },
            {
                "username": "moyun_lv2",
                "email": "moyun_lv2@moyun.demo",
                "nick_name": "秀才·苏清",
                "level_code": "LV2",
                "total_points": 185,
                "available_points": 185,
                "spent_points": 0,
                "unlocked": ["FIRST_READ", "STREAK_3", "CHAR_PRACTICE_5"],
                "in_progress": [("READ_5", 3), ("STREAK_7", 3)],
                "streak_days": 3,
                "checked_today": True,
                "grant_vip": False,
                "ledgers": [
                    (45, "连续阅读 3 篇诗词与蒙学经典", "behavior", "READ_WORK_COMPLETE", "earn", now - timedelta(days=2)),
                    (20, "解锁成就「开卷有益」", "achievement", "FIRST_READ", "earn", now - timedelta(days=2)),
                    (30, "解锁成就「初试笔锋」", "achievement", "CHAR_PRACTICE_5", "earn", now - timedelta(days=1)),
                    (45, "连续 3 日晨读签到累计奖励", "checkin", "daily_checkin", "earn", now - timedelta(hours=2)),
                    (30, "解锁成就「三日晨读」", "achievement", "STREAK_3", "earn", now - timedelta(hours=2)),
                    (15, "伴学临摹汉字奖励", "behavior", "CHAR_PRACTICE", "earn", now - timedelta(hours=1)),
                ],
            },
            {
                "username": "moyun_vip",
                "email": "moyun_vip@moyun.demo",
                "nick_name": "学士·沈砚VIP",
                "level_code": "LV3",
                "total_points": 680,
                "available_points": 620,
                "spent_points": 60,
                "unlocked": ["FIRST_READ", "READ_5", "STREAK_3", "STREAK_7", "CHAR_PRACTICE_5", "COURSE_QUIZ_PASS"],
                "in_progress": [("READ_10", 7)],
                "streak_days": 7,
                "checked_today": True,
                "grant_vip": True,
                "ledgers": [
                    (120, "累计完成 7 篇诗词精读打卡", "behavior", "READ_WORK_COMPLETE", "earn", now - timedelta(days=6)),
                    (200, "7 日晨读签到阶梯累计奖励", "checkin", "daily_checkin", "earn", now - timedelta(hours=4)),
                    (80, "解锁成就「七日书香」", "achievement", "STREAK_7", "earn", now - timedelta(hours=4)),
                    (280, "历史成就与课程测验累计奖励", "achievement", "multi_awards", "earn", now - timedelta(days=3)),
                    (-60, "补签与兑换礼券消耗", "manual", "demo_spend", "spend", now - timedelta(days=2)),
                ],
            },
        ]

        ladder_map = {item["day"]: item["points"] for item in checkin_ladder}
        for spec in demo_specs:
            member = Member.objects.filter(tenant=tenant, username=spec["username"]).first()
            if member is None:
                member = Member.objects.create_user(
                    username=spec["username"],
                    email=spec["email"],
                    password=demo_password,
                    tenant=tenant,
                    nick_name=spec["nick_name"],
                    status="active",
                    is_active=True,
                )
            else:
                member.email = spec["email"]
                member.nick_name = spec["nick_name"]
                member.status = "active"
                member.is_active = True
                member.is_deleted = False
                member.set_password(demo_password)
                member.save()

            profile, _ = TenantUserProfile.objects.get_or_create(
                tenant=tenant, member=member, defaults={"is_points_enabled": True}
            )
            _reset_member_app_growth(tenant, app, member)

            acct, _ = AppUserPointsAccount.objects.update_or_create(
                tenant=tenant,
                application=app,
                member=member,
                defaults={
                    "tenant_user_profile": profile,
                    "total_points": spec["total_points"],
                    "available_points": spec["available_points"],
                    "points_earned_total": spec["total_points"],
                    "points_spent_total": spec["spent_points"],
                    "current_level": lvl_map[spec["level_code"]],
                    "level_updated_at": now,
                    "last_points_update": now,
                    "is_enabled": True,
                },
            )

            # Seed ledger history
            running = 0
            for delta, reason, cat, subcat, ptype, ts in spec["ledgers"]:
                _record_demo_ledger(
                    profile=profile,
                    account=acct,
                    tenant=tenant,
                    application=app,
                    member=member,
                    delta=delta,
                    balance_before=running,
                    reason=reason,
                    category=cat,
                    subcategory=subcat,
                    point_type=ptype,
                    created_at=ts,
                )
                running += delta

            # Seed achievements
            for code in spec["unlocked"]:
                ach = ach_map[code]
                MemberAppAchievement.objects.create(
                    tenant=tenant,
                    application=app,
                    member=member,
                    app_account=acct,
                    achievement=ach,
                    status="unlocked",
                    current_value=ach.target_value,
                    completion_count=1,
                    first_unlocked_at=now - timedelta(hours=2),
                    last_unlocked_at=now - timedelta(hours=2),
                    reward_claimed=True,
                    reward_claimed_at=now - timedelta(hours=2),
                )
            for code, cur_val in spec["in_progress"]:
                ach = ach_map[code]
                MemberAppAchievement.objects.create(
                    tenant=tenant,
                    application=app,
                    member=member,
                    app_account=acct,
                    achievement=ach,
                    status="in_progress",
                    current_value=cur_val,
                    completion_count=0,
                )

            # Seed check-in streak & records
            end_date = today if spec["checked_today"] else (today - timedelta(days=1))
            n_days = spec["streak_days"]
            UserCheckinStreak.objects.create(
                tenant=tenant,
                application=app,
                member=member,
                scope_key=scope_key,
                current_streak=n_days,
                max_streak=n_days,
                total_days=n_days,
                last_checkin_date=end_date,
            )
            for i in range(n_days):
                day_num = i + 1
                d_date = end_date - timedelta(days=(n_days - 1 - i))
                UserCheckinRecord.objects.create(
                    tenant=tenant,
                    application=app,
                    member=member,
                    scope_key=scope_key,
                    checkin_date=d_date,
                    streak_day=day_num,
                    reward_points=ladder_map.get(day_num, 10),
                    is_recheckin=False,
                )

            if spec["grant_vip"]:
                VipExpirationService.grant_app_vip_tag(
                    tenant=tenant,
                    application=app,
                    member=member,
                    tag=vip_tag,
                    duration_days=30,
                    grant_method="manual",
                    reason="墨韵示范 VIP 账号",
                )
            AppGrowthClock.bump_account_entitlement_version(acct)
            self.stdout.write(
                self.style.SUCCESS(
                    f"示范账号就绪: {spec['email']} ({spec['nick_name']}, {spec['level_code']}, "
                    f"pts={spec['available_points']}, vip={spec['grant_vip']})"
                )
            )
