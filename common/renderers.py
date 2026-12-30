"""
标准响应渲染器模块，确保所有API返回统一格式
"""
import json
from rest_framework.renderers import JSONRenderer
from rest_framework.utils.serializer_helpers import ReturnList, ReturnDict
from rest_framework.response import Response
from rest_framework.status import is_success, is_client_error, is_server_error

class StandardJSONRenderer(JSONRenderer):
    """
    统一响应格式的JSON渲染器
    
    将所有API响应包装为以下格式：
    {
        "success": true/false,
        "code": 2000,
        "message": "操作成功/失败信息",
        "data": { ... }
    }
    """
    
    def render(self, data, accepted_media_type=None, renderer_context=None):
        """
        渲染响应数据为标准格式的JSON
        
        Args:
            data: 原始响应数据
            accepted_media_type: 接受的媒体类型
            renderer_context: 渲染上下文
            
        Returns:
            bytes: 渲染后的JSON字节数据
        """
        if renderer_context is None:
            renderer_context = {}
            
        response = renderer_context.get('response')
        request = renderer_context.get('request')
        
        # 跳过OpenAPI schema端点，直接返回原始数据
        if request and request.path in ['/api/v1/schema/', '/api/v1/schema']:
            return super().render(data, accepted_media_type, renderer_context)
        
        # 跳过drf-spectacular的OpenAPI格式（检查Content-Type）
        if accepted_media_type and 'openapi' in str(accepted_media_type).lower():
            return super().render(data, accepted_media_type, renderer_context)
        
        # 跳过OpenAPI格式的数据（检查数据结构）
        if isinstance(data, dict) and 'openapi' in data and 'info' in data and 'paths' in data:
            return super().render(data, accepted_media_type, renderer_context)
        
        # 已处理过的标准格式响应直接返回
        if isinstance(data, dict) and all(k in data for k in ['success', 'code', 'message', 'data']):
            return super().render(data, accepted_media_type, renderer_context)
            
        # 获取响应状态码
        status_code = response.status_code if response else 200
        
        # 标准响应结构（错误响应与 custom_exception_handler 保持同构，统一包含 error_code）
        is_ok = is_success(status_code)
        standard_response = {
            'success': is_ok,
            'code': self._get_business_code(status_code, data),
            'message': self._get_message(status_code, data),
            'data': self._get_response_data(data, status_code)
        }
        if not is_ok:
            standard_response['error_code'] = self._get_error_code(status_code, data)
        
        # 调用父类渲染方法
        return super().render(standard_response, accepted_media_type, renderer_context)
    
    def _get_business_code(self, status_code, data):
        """获取业务状态码"""
        # 仅当响应体本身已是标准信封结构（整数 code 且包含 success/message）时复用其 code，防止覆盖业务字段（如 PresetWordlist.code）
        if (
            isinstance(data, dict)
            and isinstance(data.get('code'), int)
            and not isinstance(data.get('code'), bool)
            and ('success' in data or 'message' in data)
        ):
            return data['code']
            
        # 根据HTTP状态码映射业务状态码
        if is_success(status_code):
            return 2000  # 成功
        elif status_code == 401:
            return 4001  # 认证失败
        elif status_code == 403:
            return 4003  # 权限不足
        elif status_code == 404:
            return 4040  # 资源不存在 (规避 4004 撞码)
        elif status_code == 409:
            return 4090  # 状态冲突
        elif status_code == 410:
            return 4100  # 已下架 / 已失效
        elif status_code == 429:
            return 4029  # 请求过于频繁
        elif is_client_error(status_code):
            return 4000  # 客户端错误
        elif is_server_error(status_code):
            return 5000  # 服务器错误
        else:
            return status_code
    
    def _get_error_code(self, status_code, data):
        """为非成功响应提供统一的 error_code 字符串标识"""
        if isinstance(data, dict) and isinstance(data.get('error_code'), str) and data['error_code'].strip():
            return data['error_code'].strip()
        status_error_map = {
            400: 'VALIDATION_ERROR',
            401: 'AUTH_NOT_AUTHENTICATED',
            403: 'AUTH_PERMISSION_DENIED',
            404: 'NOT_FOUND',
            405: 'METHOD_NOT_ALLOWED',
            409: 'CONFLICT',
            410: 'CONTENT_UNPUBLISHED',
            429: 'RATE_LIMITED',
        }
        if status_code in status_error_map:
            return status_error_map[status_code]
        if is_server_error(status_code):
            return 'INTERNAL_SERVER_ERROR'
        return 'REQUEST_FAILED'

    def _get_message(self, status_code, data):
        """获取响应消息"""
        # 如果响应数据中包含message/detail/error字段，优先提取可读消息
        if isinstance(data, dict):
            if 'message' in data and data['message'] not in (None, ''):
                return data['message']
            elif 'detail' in data and data['detail'] not in (None, ''):
                return data['detail']
            elif not is_success(status_code) and 'error' in data:
                err_val = data['error']
                if isinstance(err_val, str) and err_val.strip():
                    return err_val.strip()
                if isinstance(err_val, list) and err_val:
                    return str(err_val[0])
                
        # 根据状态码返回默认消息
        if is_success(status_code):
            return '操作成功'
        elif status_code == 401:
            return '认证失败'
        elif status_code == 403:
            return '权限不足'
        elif status_code == 404:
            return '资源不存在'
        elif status_code == 409:
            return '资源状态冲突'
        elif status_code == 410:
            return '资源已下架或失效'
        elif status_code == 429:
            return '请求过于频繁，请稍后重试'
        elif is_client_error(status_code):
            return '请求参数错误'
        elif is_server_error(status_code):
            return '服务器内部错误'
        else:
            return '未知错误'
    
    def _get_response_data(self, data, status_code):
        """获取响应数据体"""
        if data is None:
            return None
            
        # 处理列表和字典数据
        if isinstance(data, (ReturnList, list)):
            return data
        elif isinstance(data, (ReturnDict, dict)):
            # 检查是否为分页格式
            if 'pagination' in data and 'results' in data:
                # 保留分页格式，不做处理
                return data
            
            # 移除可能存在的消息字段，避免重复
            # 注意：不要移除业务数据中的'code'字段，只移除顶层的元信息字段
            result = data.copy()
            
            # 只有在数据明确包含标准响应结构时才移除这些字段
            # 通过检查是否同时包含success和message来判断
            if 'success' in result and 'message' in result:
                for key in ['success', 'code', 'message', 'detail', 'error_code']:
                    if key in result:
                        result.pop(key)
            else:
                # 对于普通的业务数据，只移除明确的错误信息字段，保留业务字段
                for key in ['detail']:
                    if key in result:
                        result.pop(key)
                if not is_success(status_code):
                    for key in ['error', 'error_code', 'message']:
                        if key in result and isinstance(result[key], (str, list)):
                            result.pop(key)
            
            if not is_success(status_code) and not result:
                return None
            return result
        else:
            return data 