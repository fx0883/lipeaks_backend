"""
菜单路由视图
"""
import logging
import posixpath
import re
from rest_framework import status
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from common.permissions import IsSuperAdminUser, IsAdminUser
from common.utils.user_permissions import is_super_admin, is_admin
from drf_spectacular.utils import extend_schema

from common.models import Config
from ..models import Menu, UserMenu
from ..serializers import RoutesResponseSerializer

logger = logging.getLogger(__name__)


def build_route_from_menu(menu, allowed_menu_ids=None, children_by_parent=None):
    """
    从菜单对象构建路由配置（支持传入预加载的 children_by_parent 映射，彻底消除递归 N+1 查询）
    """
    meta = {
        'title': menu.title,
        'rank': menu.rank,
        'showLink': menu.show_link
    }
    if menu.icon:
        meta['icon'] = menu.icon
    if menu.extra_icon:
        meta['extraIcon'] = menu.extra_icon
    if menu.show_parent is not None:
        meta['showParent'] = menu.show_parent
    if menu.roles:
        meta['roles'] = menu.roles
    if menu.auths:
        meta['auths'] = menu.auths
    if menu.keep_alive is not None:
        meta['keepAlive'] = menu.keep_alive
    if menu.frame_src:
        meta['frameSrc'] = menu.frame_src
    if menu.frame_loading is not None:
        meta['frameLoading'] = menu.frame_loading
    if menu.hidden_tag is not None:
        meta['hiddenTag'] = menu.hidden_tag
    if menu.dynamic_level is not None:
        meta['dynamicLevel'] = menu.dynamic_level
    if menu.active_path:
        meta['activePath'] = menu.active_path

    if menu.transition_name or menu.enter_transition or menu.leave_transition:
        transition = {}
        if menu.transition_name:
            transition['name'] = menu.transition_name
        if menu.enter_transition:
            transition['enterTransition'] = menu.enter_transition
        if menu.leave_transition:
            transition['leaveTransition'] = menu.leave_transition
        meta['transition'] = transition

    route = {
        'path': menu.path,
        'name': menu.name,
        'meta': meta
    }
    if menu.component:
        route['component'] = menu.component
    if menu.redirect:
        route['redirect'] = menu.redirect

    if children_by_parent is None:
        all_active = list(Menu.objects.filter(is_active=True).order_by('rank'))
        children_by_parent = {}
        for m in all_active:
            children_by_parent.setdefault(m.parent_id, []).append(m)

    children = children_by_parent.get(menu.id, [])
    if allowed_menu_ids is not None:
        children = [c for c in children if c.id in allowed_menu_ids]
    if children:
        route['children'] = [
            build_route_from_menu(
                child,
                allowed_menu_ids=allowed_menu_ids,
                children_by_parent=children_by_parent,
            )
            for child in children
        ]

    return route


def _load_active_menu_tree():
    """一次性加载所有启用菜单并按 parent_id 分组（固定 1 次 SQL）"""
    all_active = list(Menu.objects.filter(is_active=True).order_by('rank'))
    children_by_parent = {}
    for m in all_active:
        children_by_parent.setdefault(m.parent_id, []).append(m)
    return all_active, children_by_parent


APP_ADMIN_ALLOWED_APPLICATION_PATHS = (
    '/application/capabilities',
    '/application/points-level',
    '/application/vip-tags',
    '/application/achievements',
    '/application/achievement-progress',
    '/application/points-rules',
    '/application/points-account',
    '/application/checkin-rule',
    '/application/checkin-record',
    '/application/quota-audit',
)


def _path_matches_prefix(path: str, prefix: str) -> bool:
    """严格路径边界前缀匹配：仅匹配 prefix 本身或 prefix/ 子路径，防止 /cms-admin 等越权误放行"""
    return path == prefix or path.startswith(prefix + '/')


def is_route_allowed_for_app_admin(route):
    """
    判断路由项是否对应用管理员开放
    严格白名单模式（归一化路径 + 精确路径边界匹配）：
    - 拒绝任何含 `..` 路径段、`\\`、控制字符或协议相对 `//` 的异常路径
    - 通过 posixpath.normpath 折叠重复斜杠与 `.` 段，防止 /feedback//email/templates 等绕过
    - 空路径不再无条件放行，仅允许明确的白名单根路由名
    """
    raw_path = (route.get('path') or '').strip().lower()
    name = (route.get('name') or '').strip().lower()

    if raw_path:
        if raw_path.startswith('//') or '\\' in raw_path or any(ord(c) < 32 for c in raw_path):
            return False
        collapsed = re.sub(r'/+', '/', raw_path)
        if any(seg == '..' for seg in collapsed.split('/')):
            return False
        normalized = posixpath.normpath(collapsed)
        if normalized == '.':
            path = ''
        else:
            path = '/' if normalized == '/' else normalized.rstrip('/')
    else:
        path = ''

    # 空路径仅放行精确的根模块名，严禁无条件放行任意空路径路由
    if not path:
        return name in ('cms', 'dashboard', 'welcome', 'home')

    # 1. 严格白名单：CMS、反馈管理（排除租户级邮件模板配置）、墨韵（排除运维监控）以及首页/仪表盘开放
    if _path_matches_prefix(path, '/cms'):
        return True
    if _path_matches_prefix(path, '/feedback'):
        if _path_matches_prefix(path, '/feedback/email/templates') or 'emailtemplate' in name:
            return False
        return True
    if _path_matches_prefix(path, '/moyun'):
        if _path_matches_prefix(path, '/moyun/ops-monitor') or 'opsmonitor' in name:
            return False
        return True
    if path == '/application':
        return True
    if path in APP_ADMIN_ALLOWED_APPLICATION_PATHS:
        return True
    if (
        path == '/'
        or _path_matches_prefix(path, '/welcome')
        or _path_matches_prefix(path, '/dashboard')
        or _path_matches_prefix(path, '/home')
    ):
        return True

    # 2. 其它一切路由严禁向应用管理员开放
    return False


def filter_routes_for_app_admin(routes):
    """递归过滤路由树，只保留应用管理员可见节点"""
    filtered = []
    for r in routes:
        if is_route_allowed_for_app_admin(r):
            item = dict(r)
            if 'children' in item:
                filtered_children = filter_routes_for_app_admin(item['children'] or [])
                if not filtered_children:
                    continue
                item['children'] = filtered_children
            filtered.append(item)
    return filtered


class AdminRoutesView(APIView):
    """
    管理员菜单路由API
    提供前端路由配置，支持超级管理员和租户管理员
    """
    permission_classes = [IsAuthenticated]
    
    @extend_schema(
        responses={200: RoutesResponseSerializer()},
        description="获取管理员菜单路由",
        summary="获取管理员菜单路由",
        tags=["菜单"]
    )
    def get(self, request):
        """
        获取管理员菜单路由
        根据用户角色返回相应的菜单路由配置
        """
        user = request.user
        
        # 判断用户是否为超级管理员
        if is_super_admin(user):
            # 单一事实来源：优先从 Menu 数据库表一次性加载建树（1 次 SQL，消除脑裂与 N+1）
            try:
                _all_menus, children_by_parent = _load_active_menu_tree()
                top_menus = [
                    m for m in children_by_parent.get(None, [])
                    if m.code != 'feedback'
                ]
                if top_menus:
                    routes = [
                        build_route_from_menu(menu, children_by_parent=children_by_parent)
                        for menu in top_menus
                    ]
                    return Response({
                        'success': True,
                        'code': 2000,
                        'message': '获取路由成功',
                        'data': routes
                    })
                logger.warning("Menu 表中未定义顶级菜单，回退读取 Config(super_admin_menu)")
            except Exception as e:
                logger.error(f"从 Menu 表构建路由失败: {str(e)}")

            # 仅在 Menu 表为空或构建异常时回退 Config 静态配置
            try:
                config = Config.objects.get(key='super_admin_menu', is_active=True)
                return Response({
                    'success': True,
                    'code': 2000,
                    'message': '获取路由成功',
                    'data': config.value
                })
            except Config.DoesNotExist:
                logger.error("超级管理员菜单配置不存在")
                return Response({
                    'success': False,
                    'code': 4040,
                    'message': '菜单配置不存在',
                    'data': [],
                    'error_code': 'MENU_CONFIG_NOT_FOUND',
                }, status=status.HTTP_404_NOT_FOUND)
        else:
            # 处理租户管理员菜单
            if user.tenant and user.is_tenant_admin:
                try:
                    # 严格按用户在【用户菜单设置】中分配激活的菜单加载
                    user_menu_ids = list(
                        UserMenu.objects.filter(user=user, is_active=True).values_list('menu_id', flat=True)
                    )
                    all_menus, children_by_parent = _load_active_menu_tree()

                    if user_menu_ids:
                        # 自动补齐已分配叶子菜单的所有祖先目录节点，避免半选父目录未入 user_menu 导致整组菜单丢失
                        parent_map = {m.id: m.parent_id for m in all_menus}
                        effective_menu_ids = set(user_menu_ids)
                        queue = list(user_menu_ids)
                        while queue:
                            mid = queue.pop()
                            pid = parent_map.get(mid)
                            if pid and pid not in effective_menu_ids:
                                effective_menu_ids.add(pid)
                                queue.append(pid)
                        top_menus = [
                            m for m in children_by_parent.get(None, [])
                            if m.id in effective_menu_ids
                        ]
                        routes = [
                            build_route_from_menu(
                                menu,
                                allowed_menu_ids=effective_menu_ids,
                                children_by_parent=children_by_parent,
                            )
                            for menu in top_menus
                        ]
                    else:
                        # 仅租户主管理员在从未配置过 UserMenu 时，默认继承租户全量顶级菜单；
                        # 对于应用管理员和普通子管理员，必须在【用户菜单设置】中勾选对应菜单才可见！未勾选任何菜单时，菜单为空！
                        if user.is_tenant_owner and not UserMenu.objects.filter(user=user).exists():
                            top_menus = children_by_parent.get(None, [])
                            routes = [
                                build_route_from_menu(menu, children_by_parent=children_by_parent)
                                for menu in top_menus
                            ]
                        else:
                            routes = []
                    
                    # 如果是应用管理员，严格过滤菜单树，仅保留控制台与 CMS 相关菜单
                    if getattr(user, 'is_app_admin', False):
                        routes = filter_routes_for_app_admin(routes)
                    
                    return Response({
                        'success': True,
                        'code': 2000,
                        'message': '获取路由成功',
                        'data': routes
                    })
                except Exception as e:
                    logger.error(f"获取用户菜单失败: {str(e)}")
            
            # 如果不是租户管理员或处理失败，返回空数组
            return Response({
                'success': True,
                'code': 2000,
                'message': '获取路由成功',
                'data': []
            }) 