"""
Docker-specific settings for the core project.
"""

from .settings import *

# 静态文件设置
STATIC_URL = '/static/'
STATIC_ROOT = os.path.join(BASE_DIR, 'staticfiles')

MEDIA_URL = '/media/'
MEDIA_ROOT = os.path.join(BASE_DIR, 'media')

# 添加白噪声中间件用于静态文件服务
MIDDLEWARE = ['whitenoise.middleware.WhiteNoiseMiddleware'] + MIDDLEWARE

# 启用白噪声的静态文件服务和压缩
STORAGES = {
    **STORAGES,
    'staticfiles': {
        'BACKEND': 'whitenoise.storage.CompressedManifestStaticFilesStorage',
    },
}

# 确保所有静态文件都能被找到
STATICFILES_DIRS = [
    os.path.join(BASE_DIR, 'static'),
]

# 调试设置
DEBUG = os.environ.get('DEBUG', 'False').lower() == 'true'

# 允许所有主机访问
ALLOWED_HOSTS = ['*']

# 数据库设置
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.mysql',
        'NAME': os.environ.get('DB_NAME', 'multi_tenant_db_dev'),
        'USER': os.environ.get('DB_USER', 'django'),
        'PASSWORD': os.environ.get('DB_PASSWORD', 'django_password'),
        'HOST': os.environ.get('DB_HOST', 'db'),
        'PORT': os.environ.get('DB_PORT', '3306'),
        'OPTIONS': {
            'charset': 'utf8mb4',
            'use_unicode': True,
            'init_command': "SET NAMES 'utf8mb4' COLLATE 'utf8mb4_unicode_ci'",
            'autocommit': True,
        },
    }
}

# Docker环境CORS配置 - 覆盖settings.py中的配置
CORS_ALLOW_ALL_ORIGINS = os.getenv('CORS_ALLOW_ALL_ORIGINS', 'True').lower() in ('true', '1', 'yes')
CORS_ALLOWED_ORIGINS = [
    # 本地开发环境
    "http://localhost",
    "http://localhost:80",
    "http://localhost:8000",
    "http://localhost:3000",
    "http://localhost:8848",
    "http://127.0.0.1",
    "http://127.0.0.1:80",
    "http://127.0.0.1:8000",
    "http://127.0.0.1:3000",
    "http://127.0.0.1:8848",
    # 生产服务器IP及端口
    "http://145.223.97.208",
    "http://145.223.97.208:80",
    "http://145.223.97.208:8000",
    "http://145.223.97.208:8848",
    "http://145.223.97.208:3000",
    "https://145.223.97.208",
    "https://145.223.97.208:8848",
    # 生产域名
    "http://lipeaks.cloud",
    "https://lipeaks.cloud",
    "http://www.lipeaks.cloud",
    "https://www.lipeaks.cloud",
    "http://admin.lipeaks.cloud",
    "https://admin.lipeaks.cloud",
    "http://api.lipeaks.cloud",
    "https://api.lipeaks.cloud",
    "http://viscase.lipeaks.cloud",
    "https://viscase.lipeaks.cloud",
    # 历史环境
    "http://espressox.online",
    "https://espressox.online",
    "http://backend.espressox.online",
    "https://backend.espressox.online",
    "http://admin.espressox.online",
    "https://admin.espressox.online",
    'http://43.142.76.105',
    'http://43.142.76.105:80',
    'http://43.142.76.105:8000',
    'http://43.142.76.105:8848',
]

# CSRF可信源 - Docker环境
CSRF_TRUSTED_ORIGINS = [
    'http://localhost',
    'http://localhost:80',
    'http://localhost:8000',
    'http://localhost:8848',
    'http://127.0.0.1',
    'http://127.0.0.1:80',
    'http://127.0.0.1:8000',
    'http://127.0.0.1:8848',
    'http://145.223.97.208',
    'http://145.223.97.208:80',
    'http://145.223.97.208:8000',
    'http://145.223.97.208:8848',
    'http://145.223.97.208:3000',
    'https://145.223.97.208',
    'https://145.223.97.208:8848',
    'http://lipeaks.cloud',
    'https://lipeaks.cloud',
    'http://www.lipeaks.cloud',
    'https://www.lipeaks.cloud',
    'http://admin.lipeaks.cloud',
    'https://admin.lipeaks.cloud',
    'http://api.lipeaks.cloud',
    'https://api.lipeaks.cloud',
    'http://viscase.lipeaks.cloud',
    'https://viscase.lipeaks.cloud',
    'http://espressox.online',
    'https://espressox.online',
    'http://backend.espressox.online',
    'https://backend.espressox.online',
    'http://admin.espressox.online',
    'https://admin.espressox.online',
    'http://43.142.76.105',
    'http://43.142.76.105:80',
    'http://43.142.76.105:8000',
    'http://43.142.76.105:8848',
]

_moyun_origins = [
    origin.strip()
    for origin in os.getenv(
        'MOYUN_ALLOWED_ORIGINS',
        'https://moyun.cloud,https://www.moyun.cloud,https://admin.lipeaks.cloud',
    ).split(',')
    if origin.strip()
]
for _origin in _moyun_origins:
    if _origin not in CORS_ALLOWED_ORIGINS:
        CORS_ALLOWED_ORIGINS.append(_origin)
    if _origin not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS.append(_origin)


# 反向代理（Traefik）终止 TLS 后以 HTTP 转发给 Django，
# 需要信任 X-Forwarded-Proto，否则 request.is_secure() 恒为 False，
# 导致接口返回的图片绝对地址是 http://（客户端会被 308 重定向，部分客户端无法跟随）。
# 本地直连（无代理、不带该头）时仍然是 http，不受影响；
# 如需关闭可设置环境变量 TRUST_PROXY_SSL_HEADER=False。
if os.getenv('TRUST_PROXY_SSL_HEADER', 'True').lower() in ('true', '1', 'yes'):
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
