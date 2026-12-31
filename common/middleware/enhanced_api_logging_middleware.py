"""
增强的API日志中间件
提供更全面的API请求和响应日志记录功能
"""
import json
import logging
import re
import time
import traceback
import concurrent.futures
import atexit
from datetime import datetime
from django.conf import settings
from django.db import connection, transaction
from django.utils.deprecation import MiddlewareMixin
from django.urls import resolve
from django.db.models import F
from django.core.exceptions import RequestDataTooBig
from common.utils.sensitive import mask_sensitive_data, sanitize_moyun_path
from common.utils.network import get_client_ip

logger = logging.getLogger(__name__)

_MOYUN_BODY_SKIP_RE = re.compile(
    r"^/api/v1/moyun/(?:"
    r"worksheets/uploads/[^/]+/files/|"
    r"admin/works/[^/]+/upload-media/|"
    r"admin/works/[^/]+/media-preview/[^/]+/|"
    r"admin/course-lessons/[^/]+/upload-media/|"
    r"admin/course-lessons/[^/]+/media-preview/|"
    r"admin/course-lessons/[^/]+/vocab-audio-preview/[^/]+/|"
    r"admin/course-lessons/[^/]+/coach-audio-preview/[^/]+/[^/]+/|"
    r"worksheets/[^/]+/files/[^/]+/download/|"
    r"privacy/exports/[^/]+/download/|"
    r"sample-packs/download/[^/]+/|"
    r"works/[^/]+/[^/]+/pdf/[^/]+/|"
    r"courses/levels/[^/]+/lessons/[^/]+/pdf/[^/]+/|"
    r"admin/stratagems/[^/]+/upload-media/|"
    r"admin/stratagems/[^/]+/media-preview/[^/]+/|"
    r"admin/stratagems/[^/]+/vocab-audio-preview/[^/]+/|"
    r"stratagems/[^/]+/pdf/[^/]+/"
    r")"
)
_MOYUN_REDACT_PATHS = (
    "/api/v1/auth/",
    "/api/v1/moyun/auth/",
    "/api/v1/moyun/account/",
    "/api/v1/moyun/sample-packs/",
    "/api/v1/moyun/privacy/",
)
_MOYUN_REDACT_KEYS = frozenset({
    "token", "credential", "id_token", "download_url", "email", "user_email", "username", "nick_name", "avatar", "next", "access_token", "refresh_token"
})


def _is_moyun_body_skipped(path: str) -> bool:
    return bool(_MOYUN_BODY_SKIP_RE.match(path))


_REDACTED_PLACEHOLDER = "******"


def _redact_moyun_payload(path: str, payload):
    if not any(path.startswith(prefix) for prefix in _MOYUN_REDACT_PATHS):
        return payload
    if isinstance(payload, dict):
        return {
            k: (_REDACTED_PLACEHOLDER if str(k).lower() in _MOYUN_REDACT_KEYS else _redact_moyun_payload(path, v))
            for k, v in payload.items()
        }
    if isinstance(payload, list):
        return [_redact_moyun_payload(path, item) for item in payload]
    return payload

# 全局后台日志写入工作线程池
_API_LOG_MAX_WORKERS = getattr(settings, 'API_LOG_MAX_WORKERS', 4)
_log_executor = concurrent.futures.ThreadPoolExecutor(
    max_workers=_API_LOG_MAX_WORKERS,
    thread_name_prefix='api_log_worker_'
)
atexit.register(lambda: _log_executor.shutdown(wait=False))


def _do_save_log_entry(log_data, close_connection=True):
    """
    物理写库保存 API 日志。
    - 后台线程模式 (close_connection=True)：显式回收线程数据库连接，防止连接池泄漏。
    - 同步模式 (close_connection=False)：复用调用方连接，避免在 atomic/请求生命周期内调用
      connection.close() 导致 Django 将连接标记为 needs_rollback=True 并抛出 TransactionManagementError。
    """
    try:
        if not close_connection and connection.needs_rollback:
            logger.warning("当前数据库连接处于回滚状态，跳过同步写入API日志")
            return

        from common.models import APILog

        sanitized_path = log_data.get('request_path') or ''
        pre_sanitized = bool(log_data.get('_pre_sanitized'))
        req_body = log_data.get('request_body') if pre_sanitized else _redact_moyun_payload(sanitized_path, mask_sensitive_data(log_data.get('request_body')))
        query_params = log_data.get('query_params') if pre_sanitized else _redact_moyun_payload(sanitized_path, mask_sensitive_data(log_data.get('query_params')))
        resp_body = log_data.get('response_body') if pre_sanitized else _redact_moyun_payload(sanitized_path, mask_sensitive_data(log_data.get('response_body')))
        log_entry = APILog(
            user_id=None if log_data.get('is_member') else log_data.get('user_id'),
            tenant_id=log_data.get('tenant_id'),
            request_method=log_data.get('request_method'),
            request_path=sanitized_path,
            view_name=log_data.get('view_info', {}).get('view_name') if isinstance(log_data.get('view_info'), dict) else None,
            status_code=log_data.get('status_code'),
            status_type=log_data.get('status_type', 'success'),
            response_time=log_data.get('response_time', 0),
            ip_address=log_data.get('ip_address', '127.0.0.1'),
            user_agent=log_data.get('user_agent'),
            request_body=req_body,
            query_params=query_params,
            response_body=resp_body,
            error_message=log_data.get('error_message')
        )
        if not close_connection and connection.in_atomic_block:
            with transaction.atomic():
                log_entry.save()
        else:
            log_entry.save()
    except Exception as e:
        logger.error(f"保存API日志失败: {str(e)}")
        logger.error(traceback.format_exc())
    finally:
        # 仅在后台独立线程中回收数据库连接，避免破坏调用方事务上下文
        if close_connection:
            connection.close()


class EnhancedAPILoggingMiddleware(MiddlewareMixin):
    """
    增强型API日志中间件
    记录API请求和响应的详细信息，并提供性能监控功能
    """
    
    def __init__(self, get_response=None):
        super().__init__(get_response)
        self.get_response = get_response
    
    def _should_log(self, request):
        """
        判断是否应该记录该请求的日志
        
        Args:
            request: HTTP请求对象
        
        Returns:
            布尔值，指示是否应该记录日志
        """
        # 只记录API请求的日志
        if not request.path.startswith('/api/'):
            return False
        
        # 不记录静态文件请求
        if request.path.startswith(('/static/', '/media/')):
            return False
        
        # 不记录API文档请求
        if request.path.startswith(('/api/v1/schema/', '/api/v1/docs/', '/api/v1/redoc/')):
            return False
            
        # 不记录健康检查请求
        if request.path.startswith('/api/v1/health/'):
            return False
        
        return True
    
    def _get_request_body(self, request):
        """
        安全地获取请求体内容
        
        Args:
            request: HTTP请求对象
        
        Returns:
            字典或None: 请求体内容
        """
        if _is_moyun_body_skipped(request.path):
            return None
        try:
            # 尝试访问请求体，可能会抛出RequestDataTooBig异常
            if not request.body:
                return None
        except RequestDataTooBig:
            # 请求体过大，超过DATA_UPLOAD_MAX_MEMORY_SIZE限制
            logger.warning(f"请求体过大，超过DATA_UPLOAD_MAX_MEMORY_SIZE限制: {sanitize_moyun_path(request.path)}")
            return {'error': 'Request body too large', 'message': '请求体超过大小限制'}
        except Exception as e:
            # 捕获其他异常
            logger.warning(f"访问请求体时发生错误: {str(e)}")
            return {'error': f"访问请求体失败: {str(e)}"}
            
        content_type = request.content_type.lower() if request.content_type else ''
        
        try:
            if 'application/json' in content_type:
                parsed = json.loads(request.body.decode('utf-8'))
            elif 'multipart/form-data' in content_type:
                # 不记录文件内容，只记录文件名
                files_info = {}
                if request.FILES:
                    for key, file_obj in request.FILES.items():
                        files_info[key] = {
                            'name': file_obj.name,
                            'size': file_obj.size,
                            'content_type': file_obj.content_type
                        }
                parsed = {
                    'form': dict(request.POST.items()),
                    'files': files_info
                }
            elif 'application/x-www-form-urlencoded' in content_type:
                parsed = dict(request.POST.items())
            else:
                if any(request.path.startswith(prefix) for prefix in _MOYUN_REDACT_PATHS):
                    parsed = {'redacted': True, 'length': len(request.body)}
                else:
                    # 其他内容类型，尝试记录为字符串
                    parsed = {'raw': request.body.decode('utf-8', errors='replace')[:1000]}
            return _redact_moyun_payload(request.path, mask_sensitive_data(parsed))
        except Exception as e:
            logger.warning(f"无法解析请求体: {str(e)}")
            return {'error': f"无法解析请求体: {str(e)}"}
    
    def _get_response_body(self, response, request_path=""):
        """
        安全地获取响应体内容（防流式卡死，递归脱敏）
        
        Args:
            response: HTTP响应对象
            request_path: 已脱敏或原始请求路径
        
        Returns:
            字典或字符串: 响应体内容
        """
        if request_path and _is_moyun_body_skipped(request_path):
            return {'skipped': True, 'content_type': response.get('Content-Type', '')}
        try:
            # 1. 显式流式拦截，防止读取阻塞或抛异常
            if getattr(response, 'streaming', False):
                return {'streaming': True, 'content_type': response.get('Content-Type', '')}

            if hasattr(response, 'data'):
                # DRF响应
                return _redact_moyun_payload(request_path, mask_sensitive_data(response.data))
            elif hasattr(response, 'content'):
                # 标准Django响应
                content_type = response.get('Content-Type', '')
                if content_type and 'application/json' in content_type.lower():
                    parsed = json.loads(response.content.decode('utf-8'))
                    return _redact_moyun_payload(request_path, mask_sensitive_data(parsed))
                else:
                    # 非JSON响应，返回内容类型
                    return {'content_type': content_type}
            return None
        except Exception as e:
            logger.warning(f"无法解析响应体: {str(e)}")
            return {'error': f"无法解析响应体: {str(e)}"}
    
    def _get_client_ip(self, request):
        """
        获取客户端真实 IP 地址（防御 X-Forwarded-For 伪造）
        
        Args:
            request: HTTP请求对象
        
        Returns:
            字符串: 客户端IP地址
        """
        return get_client_ip(request)
    
    def _get_user_info(self, request):
        """
        获取用户信息
        
        Args:
            request: HTTP请求对象
            
        Returns:
            字典: 用户信息
        """
        user_info = {
            'authenticated': False,
            'id': None,
            'username': None,
            'is_admin': False,
            'is_super_admin': False,
            'tenant_id': None
        }
        
        if hasattr(request, 'user') and request.user.is_authenticated:
            is_member = (
                getattr(request, 'auth_type', None) == 'moyun_member_jwt'
                or (hasattr(request.user, '_meta') and request.user._meta.model_name == 'member')
            )
            user_info.update({
                'authenticated': True,
                'id': None if is_member else request.user.id,
                'username': None if is_member else request.user.username,
                'is_admin': False if is_member else getattr(request.user, 'is_admin', False),
                'is_super_admin': False if is_member else getattr(request.user, 'is_super_admin', False),
                'is_member': is_member,
            })
            
            if hasattr(request.user, 'tenant') and request.user.tenant:
                user_info['tenant_id'] = request.user.tenant.id
                
        return user_info
    
    def _get_view_info(self, request):
        """
        获取视图信息
        
        Args:
            request: HTTP请求对象
            
        Returns:
            字典: 视图信息
        """
        try:
            resolver_match = resolve(request.path_info)
            return {
                'view_name': resolver_match.view_name,
                'url_name': resolver_match.url_name,
                'app_name': resolver_match.app_name,
                'namespace': resolver_match.namespace,
                'kwargs': resolver_match.kwargs
            }
        except Exception:
            return {
                'view_name': 'unknown',
                'error': 'Cannot resolve view'
            }
    
    def _save_log(self, log_data):
        """
        保存日志记录（支持线程池非阻塞异步与测试强制同步）
        
        Args:
            log_data: 日志数据
            
        Returns:
            None
        """
        # 测试环境或配置要求同步执行（不关闭调用方连接，避免破坏 atomic 事务）
        if getattr(settings, 'API_LOG_SYNC', False):
            _do_save_log_entry(log_data, close_connection=False)
            return

        # 生产/正常运行环境：非阻塞异步提交到工作线程池
        try:
            _log_executor.submit(_do_save_log_entry, log_data)
        except Exception as e:
            logger.error(f"提交API日志保存任务失败: {str(e)}")
    
    def process_request(self, request):
        """
        处理请求前的操作
        
        Args:
            request: HTTP请求对象
        """
        sanitized_path = sanitize_moyun_path(request.path)
        request._api_log_sanitized_path = sanitized_path
        logger.info(f"[进入中间件] EnhancedAPILoggingMiddleware - 处理请求: {sanitized_path}")
        if not self._should_log(request):
            return None
        
        # 记录请求开始时间
        request.api_log_start_time = time.time()
        request.api_log_start_datetime = datetime.now()
        
        # 记录请求信息（预脱敏一次，避免落库阶段重复递归脱敏）
        request.api_log_data = {
            'request_method': request.method,
            'request_path': sanitized_path,
            'query_params': _redact_moyun_payload(sanitized_path, mask_sensitive_data(dict(request.GET.items()))),
            'request_body': self._get_request_body(request),
            'ip_address': self._get_client_ip(request),
            'user_agent': request.META.get('HTTP_USER_AGENT', ''),
            'view_info': self._get_view_info(request),
            'timestamp': request.api_log_start_datetime.isoformat(),
            '_pre_sanitized': True,
        }
        
        # 记录用户信息
        user_info = self._get_user_info(request)
        request.api_log_data.update(user_info)
        
        if user_info['authenticated']:
            request.api_log_data['user_id'] = user_info['id']
            request.api_log_data['tenant_id'] = user_info['tenant_id']
        
        # 记录请求日志
        logger.info(f"API请求: {request.method} {sanitized_path} - 用户: {user_info.get('username', '未登录')}")
        
        return None
    
    def process_response(self, request, response):
        """
        处理响应前的操作
        
        Args:
            request: HTTP请求对象
            response: HTTP响应对象
        
        Returns:
            HTTP响应对象
        """
        if not hasattr(request, 'api_log_start_time') or not self._should_log(request):
            return response
        
        # 计算响应时间
        response_time = int((time.time() - request.api_log_start_time) * 1000)  # 毫秒
        
        # 获取状态类型和错误信息
        status_code = response.status_code
        status_type = 'success' if 200 <= status_code < 400 else 'error'
        error_message = None
        
        sanitized_path = getattr(request, '_api_log_sanitized_path', sanitize_moyun_path(request.path))
        response_body = self._get_response_body(response, sanitized_path)
        if status_type == 'error':
            if isinstance(response_body, dict):
                error_message = response_body.get('message') or response_body.get('detail')
        
        # 若进入视图后完成了身份认证（如DRF认证类），补充更新用户信息
        if hasattr(request, 'api_log_data') and not request.api_log_data.get('authenticated', False):
            if hasattr(request, 'user') and getattr(request.user, 'is_authenticated', False):
                user_info = self._get_user_info(request)
                request.api_log_data.update(user_info)
                if user_info['authenticated']:
                    request.api_log_data['user_id'] = None if user_info.get('is_member') else user_info['id']
                    request.api_log_data['tenant_id'] = user_info['tenant_id']

        # 构造日志数据
        log_data = {
            **request.api_log_data,
            'status_code': status_code,
            'status_type': status_type,
            'response_time': response_time,
            'error_message': error_message,
            'response_body': response_body,
        }
        
        # 异步记录日志到数据库
        self._save_log(log_data)
        
        # 打印日志
        log_message = (
            f"{log_data['request_method']} {log_data['request_path']} - "
            f"{status_code} - {response_time}ms"
        )
        
        if status_type == 'success':
            logger.info(log_message)
        else:
            logger.warning(f"{log_message} - {error_message or '错误'}")
        
        # 性能监控 - 记录慢请求
        if response_time > 1000:  # 超过1秒的请求
            logger.warning(f"慢请求: {log_message}")
        
        return response
        
    def process_exception(self, request, exception):
        """
        处理视图异常
        
        Args:
            request: HTTP请求对象
            exception: 异常对象
            
        Returns:
            None (让其他中间件或异常处理器处理)
        """
        if not hasattr(request, 'api_log_start_time') or not self._should_log(request):
            return None
            
        # 记录异常信息
        sanitized_path = getattr(request, '_api_log_sanitized_path', sanitize_moyun_path(request.path))
        logger.error(f"API异常: {request.method} {sanitized_path} - {str(exception)}")
        logger.error(traceback.format_exc())
        
        # 在请求对象上记录异常信息，便于后续处理
        request.api_log_exception = {
            'message': str(exception),
            'traceback': traceback.format_exc()
        }
        
        return None
