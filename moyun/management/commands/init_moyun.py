from django.conf import settings
from django.core.management.base import BaseCommand
from applications.models import Application
from common.models import Config
from menus.models import Menu
from moyun.services.tenant import invalidate_moyun_tenant_cache
from tenants.models import Tenant, TenantQuota

MOYUN_MENUS = [
    ("moyun_works", "MoyunWorks", "/moyun/works", "/src/views/moyun/works/index.vue", "精读管理", 10, True, None),
    ("moyun_works_editor", "MoyunWorksEditor", "/moyun/works/editor", "/src/views/moyun/works/editor.vue", "精读编辑器", 11, False, "/moyun/works"),
    ("moyun_stratagems", "MoyunStratagems", "/moyun/stratagems", "/src/views/moyun/stratagems/index.vue", "三十六计", 12, True, None),
    ("moyun_stratagems_editor", "MoyunStratagemsEditor", "/moyun/stratagems/editor", "/src/views/moyun/stratagems/editor.vue", "三十六计编辑器", 13, False, "/moyun/stratagems"),
    ("moyun_course_levels", "MoyunCourseLevels", "/moyun/course-levels", "/src/views/moyun/course-levels/index.vue", "课程等级", 15, True, None),
    ("moyun_course_lessons", "MoyunCourseLessons", "/moyun/course-lessons", "/src/views/moyun/course-lessons/index.vue", "课程课节", 16, True, None),
    ("moyun_course_lessons_editor", "MoyunCourseLessonsEditor", "/moyun/course-lessons/editor", "/src/views/moyun/course-lessons/editor.vue", "课节编辑器", 17, False, "/moyun/course-lessons"),
    ("moyun_student_progress", "MoyunStudentProgress", "/moyun/student-progress", "/src/views/moyun/student-progress/index.vue", "学员进度", 18, True, None),
    ("moyun_hanzi", "MoyunHanzi", "/moyun/hanzi", "/src/views/moyun/hanzi/index.vue", "汉字专论", 20, True, None),
    ("moyun_daily_poems", "MoyunDailyPoems", "/moyun/daily-poems", "/src/views/moyun/daily-poems/index.vue", "每日诗签", 30, True, None),
    ("moyun_guides", "MoyunGuides", "/moyun/guides", "/src/views/moyun/guides/index.vue", "指南管理", 40, True, None),
    ("moyun_wordlists", "MoyunWordlists", "/moyun/wordlists", "/src/views/moyun/wordlists/index.vue", "预置词表", 50, True, None),
    ("moyun_ops_monitor", "MoyunOpsMonitor", "/moyun/ops-monitor", "/src/views/moyun/ops-monitor/index.vue", "运维监控", 60, True, None),
]


def _moyun_route_tree() -> dict:
    return {
        "path": "/moyun",
        "name": "Moyun",
        "component": "/src/layout/index.vue",
        "redirect": "/moyun/works",
        "meta": {"title": "墨韵文心", "icon": "ep:reading", "rank": 60, "showLink": True},
        "children": [
            {
                "path": path,
                "name": name,
                "component": comp,
                "meta": {
                    "title": title,
                    "rank": rank,
                    "showLink": show_link,
                    **({"activePath": active_path} if active_path else {}),
                },
            }
            for _code, name, path, comp, title, rank, show_link, active_path in MOYUN_MENUS
        ],
    }


class Command(BaseCommand):
    help = "Idempotently initialize MOYUN tenant, quota, application, and admin menus."

    def add_arguments(self, parser):
        parser.add_argument(
            "--grant-existing-app-admins",
            action="store_true",
            help="Grant non-ops MOYUN menus via UserMenu to existing tenant_owner/app-admin users.",
        )

    def handle(self, *args, **options):
        tenant, _ = Tenant.objects.update_or_create(
            code=settings.MOYUN_TENANT_CODE,
            defaults={"name": "墨韵文心", "status": "active", "is_deleted": False},
        )
        quota, _ = TenantQuota.objects.get_or_create(tenant=tenant)
        quota.max_users = 1000000
        quota.max_storage_mb = 102400
        quota.save(update_fields=["max_users", "max_storage_mb", "updated_at"])
        invalidate_moyun_tenant_cache()

        Application.original_objects.update_or_create(
            tenant=tenant,
            code=settings.MOYUN_APP_CODE,
            defaults={"name": "MOYUN Web", "status": "active", "is_active": True, "is_deleted": False},
        )

        root, _ = Menu.objects.update_or_create(
            code="moyun_root",
            defaults={
                "name": "Moyun",
                "path": "/moyun",
                "component": "/src/layout/index.vue",
                "redirect": "/moyun/works",
                "title": "墨韵文心",
                "icon": "ep:reading",
                "rank": 60,
                "show_link": True,
                "is_active": True,
                "parent": None,
            },
        )
        for code, name, path, comp, title, rank, show_link, active_path in MOYUN_MENUS:
            Menu.objects.update_or_create(
                code=code,
                defaults={
                    "name": name,
                    "path": path,
                    "component": comp,
                    "title": title,
                    "rank": rank,
                    "show_link": show_link,
                    "active_path": active_path,
                    "parent": root,
                    "is_active": True,
                },
            )

        cfg = Config.objects.filter(key="super_admin_menu", is_active=True).first()
        if cfg and isinstance(cfg.value, list):
            tree = _moyun_route_tree()
            updated = False
            new_routes = []
            for item in cfg.value:
                if item.get("path") == "/moyun":
                    new_routes.append(tree)
                    updated = True
                else:
                    new_routes.append(item)
            if not updated:
                new_routes.append(tree)
            cfg.value = new_routes
            cfg.save(update_fields=["value", "updated_at"])

        if options.get("grant_existing_app_admins"):
            from menus.models import UserMenu
            from users.models import User
            grant_menus = list(
                Menu.objects.filter(
                    code__in=[
                        "moyun_root",
                        "moyun_works",
                        "moyun_works_editor",
                        "moyun_stratagems",
                        "moyun_stratagems_editor",
                        "moyun_course_levels",
                        "moyun_course_lessons",
                        "moyun_course_lessons_editor",
                        "moyun_student_progress",
                        "moyun_hanzi",
                        "moyun_daily_poems",
                        "moyun_guides",
                        "moyun_wordlists",
                    ]
                )
            )
            admins = User.objects.filter(
                tenant=tenant, is_active=True, is_deleted=False, is_admin=True, is_super_admin=False
            )
            granted = 0
            for u in admins:
                if getattr(u, "is_super_admin", False):
                    continue
                for m in grant_menus:
                    _, created = UserMenu.objects.get_or_create(user=u, menu=m)
                    if created:
                        granted += 1
            self.stdout.write(f"Granted {granted} UserMenu links to existing app admins.")

        self.stdout.write(self.style.SUCCESS(f"Initialized MOYUN tenant ({tenant.id}), app, and menus."))
