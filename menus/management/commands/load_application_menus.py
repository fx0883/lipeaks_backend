import logging
from django.core.management.base import BaseCommand
from django.db import transaction
from common.models import Config
from menus.models import Menu

logger = logging.getLogger(__name__)


APPLICATION_MENU_DATA = {
    "path": "/application",
    "name": "ApplicationManagement",
    "code": "application",
    "redirect": "/application/index",
    "component": "Layout1",
    "meta": {
        "title": "应用管理",
        "icon": "ri:apps-line",
        "showLink": True,
        "showParent": True,
        "rank": 5
    },
    "children": [
        {
            "path": "/application/index",
            "name": "ApplicationList",
            "code": "application_list",
            "component": "/src/views/application/index.vue",
            "meta": {
                "title": "应用列表",
                "icon": "ep:list",
                "showLink": True,
                "showParent": True,
                "keepAlive": True,
                "rank": 1
            }
        },
        {
            "path": "/application/create",
            "name": "ApplicationCreate",
            "code": "application_create",
            "component": "/src/views/application/create.vue",
            "meta": {
                "title": "创建应用",
                "icon": "ep:plus",
                "showLink": False,
                "showParent": False,
                "keepAlive": False,
                "activePath": "/application/index",
                "rank": 2
            }
        },
        {
            "path": "/application/edit/:id",
            "name": "ApplicationEdit",
            "code": "application_edit",
            "component": "/src/views/application/edit.vue",
            "meta": {
                "title": "编辑应用",
                "icon": "ep:edit",
                "showLink": False,
                "showParent": False,
                "keepAlive": False,
                "activePath": "/application/index",
                "rank": 3
            }
        },
        {
            "path": "/application/detail/:id",
            "name": "ApplicationDetail",
            "code": "application_detail",
            "component": "/src/views/application/detail.vue",
            "meta": {
                "title": "应用详情",
                "icon": "ep:view",
                "showLink": False,
                "showParent": False,
                "keepAlive": False,
                "activePath": "/application/index",
                "rank": 4
            }
        },
        {
            "path": "/application/capabilities",
            "name": "ApplicationCapabilities",
            "code": "application_capabilities",
            "component": "/src/views/application/capabilities/index.vue",
            "meta": {
                "title": "应用能力与蓝图",
                "icon": "ri:shield-star-line",
                "showLink": True,
                "showParent": True,
                "keepAlive": True,
                "rank": 5
            }
        },
        {
            "path": "/application/points-level",
            "name": "ApplicationPointsLevel",
            "code": "application_points_level",
            "component": "/src/views/application/points-level/index.vue",
            "meta": {
                "title": "等级与权益矩阵",
                "icon": "ri:medal-line",
                "showLink": True,
                "showParent": True,
                "keepAlive": True,
                "rank": 6
            }
        },
        {
            "path": "/application/vip-tags",
            "name": "ApplicationVipTags",
            "code": "application_vip_tags",
            "component": "/src/views/application/vip-tags/index.vue",
            "meta": {
                "title": "应用VIP与身份标签",
                "icon": "ri:vip-crown-line",
                "showLink": True,
                "showParent": True,
                "keepAlive": True,
                "rank": 7
            }
        },
        {
            "path": "/application/achievements",
            "name": "ApplicationAchievements",
            "code": "application_achievements",
            "component": "/src/views/application/achievements/index.vue",
            "meta": {
                "title": "成就规则管理",
                "icon": "ri:trophy-line",
                "showLink": True,
                "showParent": True,
                "keepAlive": True,
                "rank": 8
            }
        },
        {
            "path": "/application/achievement-progress",
            "name": "ApplicationAchievementProgress",
            "code": "application_achievement_progress",
            "component": "/src/views/application/achievement-progress/index.vue",
            "meta": {
                "title": "成员成就与授予",
                "icon": "ri:award-line",
                "showLink": True,
                "showParent": True,
                "keepAlive": True,
                "rank": 9
            }
        },
        {
            "path": "/application/points-rules",
            "name": "ApplicationPointsRules",
            "code": "application_points_rules",
            "component": "/src/views/application/points-rules/index.vue",
            "meta": {
                "title": "行为积分规则",
                "icon": "ri:flashlight-line",
                "showLink": True,
                "showParent": True,
                "keepAlive": True,
                "rank": 10
            }
        },
        {
            "path": "/application/points-account",
            "name": "ApplicationPointsAccount",
            "code": "application_points_account",
            "component": "/src/views/application/points-account/index.vue",
            "meta": {
                "title": "积分账户与流水",
                "icon": "ri:coin-line",
                "showLink": True,
                "showParent": True,
                "keepAlive": True,
                "rank": 11
            }
        },
        {
            "path": "/application/checkin-rule",
            "name": "ApplicationCheckinRule",
            "code": "application_checkin_rule",
            "component": "/src/views/application/checkin-rule/index.vue",
            "meta": {
                "title": "签到规则管理",
                "icon": "ri:calendar-check-line",
                "showLink": True,
                "showParent": True,
                "keepAlive": True,
                "rank": 12
            }
        },
        {
            "path": "/application/checkin-record",
            "name": "ApplicationCheckinRecord",
            "code": "application_checkin_record",
            "component": "/src/views/application/checkin-record/index.vue",
            "meta": {
                "title": "签到管理",
                "icon": "ri:user-shared-line",
                "showLink": True,
                "showParent": True,
                "keepAlive": True,
                "rank": 13
            }
        },
        {
            "path": "/application/quota-audit",
            "name": "ApplicationQuotaAudit",
            "code": "application_quota_audit",
            "component": "/src/views/application/quota-audit/index.vue",
            "meta": {
                "title": "配额消耗与审计",
                "icon": "ri:bar-chart-box-line",
                "showLink": True,
                "showParent": True,
                "keepAlive": True,
                "rank": 14
            }
        },
    ]
}


def _to_super_admin_route(menu_dict):
    meta = dict(menu_dict.get("meta", {}))
    meta["roles"] = ["super_admin"]
    route = {
        "path": menu_dict["path"],
        "name": menu_dict["name"],
        "meta": meta,
    }
    if menu_dict.get("component"):
        route["component"] = menu_dict["component"]
    if menu_dict.get("redirect"):
        route["redirect"] = menu_dict["redirect"]
    if menu_dict.get("children"):
        route["children"] = [_to_super_admin_route(c) for c in menu_dict["children"]]
    return route


class Command(BaseCommand):
    help = "加载应用管理及成长/权益/成就/VIP预置菜单数据到 menu 表（不修改表结构）"

    def add_arguments(self, parser):
        parser.add_argument(
            "--force",
            action="store_true",
            help="强制重新加载菜单数据，覆盖现有同名或同code菜单",
        )
        parser.add_argument(
            "--sync-super-admin",
            action="store_true",
            help="同步更新 common_config.super_admin_menu 中的 ApplicationManagement 子菜单",
        )

    def handle(self, *args, **options):
        force = options["force"]
        sync_sa = options["sync_super_admin"]

        try:
            self.stdout.write(self.style.NOTICE("开始加载应用管理及成长权益预置菜单数据..."))

            with transaction.atomic():
                self._create_or_update_menu(APPLICATION_MENU_DATA, None, force)
                if sync_sa:
                    self._sync_super_admin_config()

            self.stdout.write(self.style.SUCCESS("应用管理及成长权益预置菜单数据加载成功！"))

        except Exception as e:
            self.stdout.write(self.style.ERROR(f"加载应用管理菜单数据失败: {str(e)}"))
            logger.error(f"加载应用管理菜单数据失败: {str(e)}", exc_info=True)
            raise

    def _sync_super_admin_config(self):
        cfg = Config.objects.filter(key="super_admin_menu").first()
        if not cfg or not isinstance(cfg.value, list):
            self.stdout.write(self.style.WARNING("未找到 super_admin_menu 配置，跳过同步。"))
            return
        sa_app_route = _to_super_admin_route(APPLICATION_MENU_DATA)
        sa_app_route["path"] = "/application/"
        new_routes = []
        replaced = False
        for item in cfg.value:
            if item.get("name") == "ApplicationManagement" or str(item.get("path", "")).rstrip("/") == "/application":
                new_routes.append(sa_app_route)
                replaced = True
            else:
                new_routes.append(item)
        if not replaced:
            new_routes.append(sa_app_route)
        cfg.value = new_routes
        cfg.save(update_fields=["value", "updated_at"])
        self.stdout.write(self.style.SUCCESS("已同步 common_config.super_admin_menu 的 ApplicationManagement 子菜单。"))

    def _create_or_update_menu(self, menu_data, parent_menu, force):
        name = menu_data.get("name")
        code = menu_data.get("code") or name.lower()
        path = menu_data.get("path")
        meta = menu_data.get("meta", {})

        existing_menu = Menu.objects.filter(name=name).first() or Menu.objects.filter(code=code).first()

        if existing_menu:
            if not force:
                self.stdout.write(
                    self.style.WARNING(f'菜单 "{name}" (code: {code}) 已存在，跳过。使用 --force 参数覆盖。')
                )
            else:
                existing_menu.name = name
                existing_menu.code = code
                existing_menu.path = path
                existing_menu.component = menu_data.get("component")
                existing_menu.redirect = menu_data.get("redirect")
                existing_menu.title = meta.get("title", "")
                existing_menu.icon = meta.get("icon", "")
                existing_menu.rank = meta.get("rank", 0)
                existing_menu.show_link = meta.get("showLink", True)
                existing_menu.show_parent = meta.get("showParent", True)
                existing_menu.keep_alive = meta.get("keepAlive", False)
                existing_menu.active_path = meta.get("activePath")
                existing_menu.parent = parent_menu
                existing_menu.is_active = True
                existing_menu.save()
                self.stdout.write(self.style.SUCCESS(f"更新菜单: {name} (ID={existing_menu.id})"))

            current_menu = existing_menu
        else:
            current_menu = Menu(
                name=name,
                code=code,
                path=path,
                component=menu_data.get("component"),
                redirect=menu_data.get("redirect"),
                title=meta.get("title", ""),
                icon=meta.get("icon", ""),
                rank=meta.get("rank", 0),
                show_link=meta.get("showLink", True),
                show_parent=meta.get("showParent", True),
                keep_alive=meta.get("keepAlive", False),
                active_path=meta.get("activePath"),
                parent=parent_menu,
                is_active=True,
                remarks="由 load_application_menus 命令初始化导入",
            )
            current_menu.save()
            self.stdout.write(self.style.SUCCESS(f"创建菜单: {name} (ID={current_menu.id})"))

        if "children" in menu_data:
            for child_data in menu_data.get("children", []):
                self._create_or_update_menu(child_data, current_menu, force)
