"""
多租户积分系统模型定义
"""
import logging
from django.db import models
from django.utils.translation import gettext_lazy as _
from django.core.validators import MinValueValidator, MaxValueValidator
from django.utils import timezone
from datetime import timedelta
from decimal import Decimal

logger = logging.getLogger(__name__)


class TenantUserProfile(models.Model):
    """
    租户用户档案表，存储用户在特定租户下的积分和等级信息
    
    这是多租户积分系统的核心表，确保同一用户在不同租户下拥有独立的积分和等级
    """
    
    # 关联信息
    member = models.ForeignKey(
        'users.Member', 
        on_delete=models.CASCADE, 
        verbose_name=_("关联成员")
    )
    tenant = models.ForeignKey(
        'tenants.Tenant', 
        on_delete=models.CASCADE, 
        verbose_name=_("关联租户")
    )
    
    # 积分信息
    total_points = models.PositiveIntegerField(_("总积分"), default=0)
    available_points = models.PositiveIntegerField(_("可用积分"), default=0)
    
    # 等级信息
    current_level = models.ForeignKey(
        'UserLevel', 
        on_delete=models.SET_NULL, 
        null=True, 
        blank=True,
        verbose_name=_("current等级")
    )
    level_updated_at = models.DateTimeField(_("等级更新时间"), null=True, blank=True)
    
    # 统计信息
    points_earned_total = models.PositiveIntegerField(_("历史总获得积分"), default=0)
    points_spent_total = models.PositiveIntegerField(_("历史总消费积分"), default=0)
    points_expired_total = models.PositiveIntegerField(_("历史总过期积分"), default=0)
    
    # 活跃度信息
    last_points_update = models.DateTimeField(_("最后积分Change时间"), null=True, blank=True)
    last_level_check = models.DateTimeField(_("最后等级检查时间"), null=True, blank=True)
    consecutive_login_days = models.PositiveIntegerField(_("连续登录天数"), default=0)
    last_login_date = models.DateField(_("最后登录日期"), null=True, blank=True)
    
    # 配置信息
    points_multiplier = models.DecimalField(
        _("积分倍数"), 
        max_digits=3, 
        decimal_places=2, 
        default=Decimal('1.00'),
        validators=[MinValueValidator(Decimal('0.01'))]
    )
    is_points_enabled = models.BooleanField(_("是否启用积分功能"), default=True)
    
    # 审计字段
    created_at = models.DateTimeField(_("创建时间"), auto_now_add=True)
    updated_at = models.DateTimeField(_("更新时间"), auto_now=True)
    
    class Meta:
        db_table = 'tenant_user_profile'
        verbose_name = _('租户用户档案')
        verbose_name_plural = _('租户用户档案')
        constraints = [
            models.UniqueConstraint(
                fields=['member', 'tenant'],
                name='unique_member_tenant'
            ),
            models.CheckConstraint(
                condition=models.Q(total_points__gte=0) & models.Q(available_points__gte=0),
                name='valid_points'
            ),
            models.CheckConstraint(
                condition=models.Q(available_points__lte=models.F('total_points')),
                name='available_points_check'
            ),
        ]
        indexes = [
            models.Index(fields=['member'], name='idx_tenant_user_profile_member'),
            models.Index(fields=['tenant'], name='idx_tenant_user_profile_tenant'),
            models.Index(fields=['tenant', 'total_points'], name='idx_tenant_user_profile_points'),
            models.Index(fields=['current_level'], name='idx_tenant_user_profile_level'),
            models.Index(fields=['tenant', 'last_points_update'], name='idx_tenant_user_profile_active'),
        ]
    
    def __str__(self):
        member_name = self.member.username if self.member else "Unknown"
        tenant_name = self.tenant.name if self.tenant else "Unknown"
        level_name = self.current_level.level_name if self.current_level else "无等级"
        return f"{member_name}@{tenant_name} - {self.total_points}分 ({level_name})"
    
    def save(self, *args, **kwargs):
        """重写保存方法，添加业务逻辑"""
        is_new = self.pk is None
        
        # 确保可用积分不超过总积分
        if self.available_points > self.total_points:
            self.available_points = self.total_points
        
        # 新建时记录日志
        if is_new:
            logger.info(f"创建租户用户档案: {self.member.username}@{self.tenant.name}")
        
        super().save(*args, **kwargs)
    
    def add_points(self, points, reason="", source_type="system"):
        """
        增加积分
        
        Args:
            points: 增加的积分数量
            reason: 积分增加原因
            source_type: 来源类型
        """
        if points <= 0:
            raise ValueError("Points amount must be greater than 0")
        
        # 应用积分倍数
        actual_points = int(points * self.points_multiplier)
        
        # 更新积分
        self.total_points += actual_points
        self.available_points += actual_points
        self.points_earned_total += actual_points
        self.last_points_update = timezone.now()
        
        self.save()
        
        logger.info(f"用户 {self.member.username}@{self.tenant.name} 获得 {actual_points} 积分: {reason}")
        
        return actual_points
    
    def spend_points(self, points, reason=""):
        """
        消费积分
        
        Args:
            points: 消费的积分数量
            reason: 消费原因
        """
        if points <= 0:
            raise ValueError("Points amount must be greater than 0")
        
        if self.available_points < points:
            raise ValueError(f"积分不足，Available points: {self.available_points}, Required: {points}")
        
        # 更新积分
        self.available_points -= points
        self.points_spent_total += points
        self.last_points_update = timezone.now()
        
        self.save()
        
        logger.info(f"用户 {self.member.username}@{self.tenant.name} 消费 {points} 积分: {reason}")
        
        return points
    
    def check_level_upgrade(self):
        """
        检查是否需要等级升级
        
        Returns:
            bool: 是否发生了等级变化
        """
        from .services import UserLevelService  # 避免循环导入
        
        level_service = UserLevelService()
        new_level = level_service.calculate_user_level(self.total_points)
        
        if new_level and (not self.current_level or new_level.level_order > self.current_level.level_order):
            old_level = self.current_level
            self.current_level = new_level
            self.level_updated_at = timezone.now()
            self.last_level_check = timezone.now()
            self.save()
            
            logger.info(f"用户 {self.member.username}@{self.tenant.name} 等级升级: {old_level} -> {new_level}")
            return True
        
        # 更新检查时间
        self.last_level_check = timezone.now()
        self.save(update_fields=['last_level_check'])
        
        return False
    
    def update_login_streak(self):
        """
        更新连续登录天数
        
        Returns:
            int: current连续登录天数
        """
        today = timezone.now().date()
        
        if self.last_login_date == today:
            # 今天已经登录过了
            return self.consecutive_login_days
        elif self.last_login_date == today - timedelta(days=1):
            # 昨天登录了，连续登录天数+1
            self.consecutive_login_days += 1
        elif not self.last_login_date or self.last_login_date < today - timedelta(days=1):
            # 超过一天没有登录，重置连续登录天数
            self.consecutive_login_days = 1
        
        self.last_login_date = today
        self.save(update_fields=['consecutive_login_days', 'last_login_date'])
        
        logger.info(f"用户 {self.member.username}@{self.tenant.name} 连续登录 {self.consecutive_login_days} 天")
        
        return self.consecutive_login_days


class UserLevel(models.Model):
    """
    用户等级配置表，定义积分阈值和权限配置
    """
    
    level_name = models.CharField(_("等级名称"), max_length=50)
    level_code = models.CharField(_("等级代码"), max_length=20, unique=True)
    level_order = models.PositiveIntegerField(_("等级序号"), unique=True)
    
    # 积分要求
    min_points = models.PositiveIntegerField(_("最低积分要求"), default=0)
    max_points = models.PositiveIntegerField(_("最高积分上限"), null=True, blank=True)
    
    # 权限配置 (JSON字段存储权限配置)
    permissions = models.JSONField(_("权限配置"), default=dict, blank=True)
    quota_config = models.JSONField(_("配额配置"), default=dict, blank=True)
    
    # 等级配置
    level_color = models.CharField(_("等级颜色"), max_length=7, default="#999999")  # 十六进制颜色
    level_icon = models.CharField(_("等级图标"), max_length=100, blank=True)
    level_description = models.TextField(_("等级描述"), blank=True)
    
    # 状态管理
    is_active = models.BooleanField(_("是否启用"), default=True)
    is_default = models.BooleanField(_("是否默认等级"), default=False)
    
    # 审计字段
    created_at = models.DateTimeField(_("创建时间"), auto_now_add=True)
    updated_at = models.DateTimeField(_("更新时间"), auto_now=True)
    
    class Meta:
        db_table = 'user_level'
        verbose_name = _('用户等级')
        verbose_name_plural = _('用户等级')
        ordering = ['level_order']
        constraints = [
            models.CheckConstraint(
                condition=models.Q(min_points__gte=0),
                name='valid_min_points'
            ),
            models.CheckConstraint(
                condition=models.Q(max_points__isnull=True) | models.Q(max_points__gt=models.F('min_points')),
                name='valid_max_points'
            ),
        ]
        indexes = [
            models.Index(fields=['is_active', 'level_order'], name='idx_user_level_active_order'),
            models.Index(fields=['min_points'], name='idx_user_level_min_points'),
        ]
    
    def __str__(self):
        return f"{self.level_name} (序号: {self.level_order})"
    
    def save(self, *args, **kwargs):
        """重写保存方法，确保只有一个默认等级"""
        if self.is_default:
            # 取消其他等级的默认状态
            UserLevel.objects.filter(is_default=True).exclude(pk=self.pk).update(is_default=False)
        
        super().save(*args, **kwargs)
    
    def is_points_in_range(self, points):
        """
        检查积分是否在current等级范围内
        
        Args:
            points: 积分数量
            
        Returns:
            bool: 是否在范围内
        """
        if points < self.min_points:
            return False
        
        if self.max_points is not None and points > self.max_points:
            return False
        
        return True
    
    def get_quota_value(self, quota_key, default=None):
        """
        获取配额配置值
        
        Args:
            quota_key: 配额键名
            default: 默认值
            
        Returns:
            配额值
        """
        return self.quota_config.get(quota_key, default)
    
    def get_permission_value(self, permission_key, default=None):
        """
        获取权限配置值
        
        Args:
            permission_key: 权限键名
            default: 默认值
            
        Returns:
            权限值
        """
        return self.permissions.get(permission_key, default)


class TenantUserPoints(models.Model):
    """
    租户用户积分记录表，记录用户在租户下的积分Change记录
    
    这个表记录所有积分Change的历史，支持积分获取、消费、过期、调整等操作
    """
    
    POINT_TYPE_CHOICES = [
        ('earn', '获得'),
        ('spend', '消费'),
        ('expire', '过期'),
        ('adjust', '调整'),
    ]
    
    CATEGORY_CHOICES = [
        ('login', '登录奖励'),
        ('checkin', '每日签到'),
        ('recheckin', '补签扣除/奖励'),
        ('behavior', '行为积分'),
        ('achievement', '成就奖励'),
        ('redeem', '积分兑换'),
        ('license', '许可证相关'),
        ('referral', '推荐奖励'),
        ('payment', '支付奖励'),
        ('community', '社区活动'),
        ('manual', '手动调整'),
        ('system', '系统操作'),
    ]
    
    SOURCE_TYPE_CHOICES = [
        ('manual', '手动操作'),
        ('system', '系统操作'),
        ('api', 'API操作'),
        ('migration', '数据迁移'),
    ]
    
    STATUS_CHOICES = [
        ('active', '有效'),
        ('expired', '已过期'),
        ('cancelled', '已取消'),
        ('adjusted', '已调整'),
    ]
    
    # 关联信息
    tenant_user_profile = models.ForeignKey(
        TenantUserProfile, 
        on_delete=models.CASCADE,
        related_name='points_records',
        verbose_name=_("租户用户档案")
    )
    tenant = models.ForeignKey(
        'tenants.Tenant', 
        on_delete=models.CASCADE, 
        verbose_name=_("租户")  # 冗余字段，便于查询优化
    )
    member = models.ForeignKey(
        'users.Member', 
        on_delete=models.CASCADE, 
        verbose_name=_("成员")  # 冗余字段，便于查询优化
    )
    application = models.ForeignKey(
        'applications.Application',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='points_records',
        verbose_name=_("关联应用")
    )
    app_account = models.ForeignKey(
        'AppUserPointsAccount',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='points_records',
        verbose_name=_("关联应用积分账户")
    )
    idempotency_key = models.CharField(_("幂等键"), max_length=128, null=True, blank=True)
    rule = models.ForeignKey(
        'AppPointsRule',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='points_records',
        verbose_name=_("关联行为积分规则")
    )
    achievement = models.ForeignKey(
        'AppAchievementDefinition',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='points_records',
        verbose_name=_("关联成就定义")
    )
    event_log = models.ForeignKey(
        'PointsBehaviorEvent',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='points_records',
        verbose_name=_("关联行为事件")
    )
    source_biz_id = models.CharField(_("来源业务ID"), max_length=128, blank=True, default='')
    balance_scope = models.CharField(_("余额作用域"), max_length=24, default='app_available')
    
    # 积分类型分类
    point_type = models.CharField(_("积分类型"), max_length=10, choices=POINT_TYPE_CHOICES)
    category = models.CharField(_("业务分类"), max_length=20, choices=CATEGORY_CHOICES)
    subcategory = models.CharField(_("子分类"), max_length=50, blank=True)
    
    # 积分数值
    points = models.IntegerField(_("积分Change数量"))  # 正数为获得，负数为消费
    balance_before = models.PositiveIntegerField(_("操作前积分余额"))
    balance_after = models.PositiveIntegerField(_("操作后积分余额"))
    
    # 租户特定信息
    tenant_multiplier = models.DecimalField(
        _("租户积分倍数"), 
        max_digits=3, 
        decimal_places=2, 
        default=Decimal('1.00')
    )
    original_points = models.PositiveIntegerField(_("倍数调整前的原始积分"), null=True, blank=True)
    
    # 关联信息
    source_type = models.CharField(_("来源类型"), max_length=20, choices=SOURCE_TYPE_CHOICES, default='system')
    source_id = models.PositiveBigIntegerField(_("关联的源记录ID"), null=True, blank=True)
    source_description = models.TextField(_("来源描述"), blank=True)
    
    # 积分生命周期
    earned_at = models.DateTimeField(_("积分获得时间"), auto_now_add=True)
    expires_at = models.DateTimeField(_("积分过期时间"), null=True, blank=True)  # NULL表示永不过期
    expired_at = models.DateTimeField(_("实际过期时间"), null=True, blank=True)
    
    # 操作信息
    operation_reason = models.TextField(_("操作原因说明"), blank=True)
    operator_id = models.PositiveBigIntegerField(_("操作人员ID"), null=True, blank=True)  # 系统操作为NULL
    batch_id = models.CharField(_("批量操作标识"), max_length=100, blank=True)
    
    # 状态管理
    status = models.CharField(_("状态"), max_length=20, choices=STATUS_CHOICES, default='active')
    is_manual = models.BooleanField(_("是否手动调整"), default=False)
    
    # 审计字段
    created_at = models.DateTimeField(_("创建时间"), auto_now_add=True)
    created_by_id = models.PositiveBigIntegerField(_("创建人ID"), null=True, blank=True)
    
    class Meta:
        db_table = 'tenant_user_points'
        verbose_name = _('租户用户积分记录')
        verbose_name_plural = _('租户用户积分记录')
        ordering = ['-created_at']
        constraints = [
            models.CheckConstraint(
                condition=models.Q(points__gt=0) | models.Q(points__lt=0),  # 积分Change不能为0
                name='points_not_zero'
            ),
            models.CheckConstraint(
                condition=models.Q(balance_after=models.F('balance_before') + models.F('points')),
                name='valid_balance'
            ),
            models.CheckConstraint(
                condition=models.Q(balance_after__gte=0),
                name='valid_balance_positive'
            ),
            models.CheckConstraint(
                condition=models.Q(tenant_multiplier__gt=0),
                name='valid_tenant_multiplier'
            ),
            models.UniqueConstraint(
                fields=['tenant', 'member', 'idempotency_key'],
                name='uniq_points_tenant_member_idem'
            ),
        ]
        indexes = [
            models.Index(
                fields=['tenant_user_profile', 'created_at'], 
                name='idx_tenant_user_points_profile'
            ),
            models.Index(
                fields=['tenant', 'member', 'created_at'], 
                name='tup_tenant_member'
            ),
            models.Index(
                fields=['tenant', 'point_type', 'category'], 
                name='idx_tenant_user_points_type'
            ),
            models.Index(
                fields=['tenant', 'expires_at', 'status'],
                name='tup_expires'
            ),
            models.Index(
                fields=['tenant', 'source_type', 'source_id'],
                name='idx_tenant_user_points_source'
            ),
            models.Index(
                fields=['application', 'member', 'created_at'],
                name='idx_tup_app_member_time'
            ),
        ]
    
    def __str__(self):
        member_name = self.member.username if self.member else "Unknown"
        tenant_name = self.tenant.name if self.tenant else "Unknown"
        points_str = f"+{self.points}" if self.points > 0 else str(self.points)
        return f"{member_name}@{tenant_name}: {points_str}分 ({self.get_category_display()})"
    
    def save(self, *args, **kwargs):
        """重写保存方法，添加验证逻辑"""
        # 验证余额计算
        if self.balance_after != self.balance_before + self.points:
            raise ValueError(f"余额计算错误: {self.balance_before} + {self.points} != {self.balance_after}")
        
        # 记录日志
        if self.pk is None:  # 新记录
            logger.info(
                f"积分记录: {self.member.username}@{self.tenant.name} "
                f"{'+' if self.points > 0 else ''}{self.points}分 "
                f"({self.get_category_display()}) - {self.operation_reason}"
            )
        
        super().save(*args, **kwargs)
    
    def is_expired(self):
        """
        检查积分是否已过期
        
        Returns:
            bool: 是否已过期
        """
        if not self.expires_at:
            return False  # 永不过期
        
        return timezone.now() > self.expires_at
    
    def expire_points(self, reason="系统自动过期"):
        """
        标记积分为过期
        
        Args:
            reason: 过期原因
        """
        if self.status != 'active':
            raise ValueError(f"只能标记有效积分为过期，Current status: {self.status}")
        
        self.status = 'expired'
        self.expired_at = timezone.now()
        self.operation_reason = f"{self.operation_reason} | 过期原因: {reason}"
        
        self.save()
        
        logger.info(f"积分过期: {self.member.username}@{self.tenant.name} {self.points}分 - {reason}")
    
    def cancel_points(self, reason=""):
        """
        取消积分记录
        
        Args:
            reason: 取消原因
        """
        if self.status != 'active':
            raise ValueError(f"只能取消有效积分，Current status: {self.status}")
        
        self.status = 'cancelled'
        self.operation_reason = f"{self.operation_reason} | 取消原因: {reason}"
        
        self.save()
        
        logger.info(f"积分取消: {self.member.username}@{self.tenant.name} {self.points}分 - {reason}")
    
    @classmethod
    def create_points_record(cls, tenant_user_profile, point_type, category, points, **kwargs):
        """
        创建积分记录的工厂方法
        
        Args:
            tenant_user_profile: 租户用户档案
            point_type: 积分类型
            category: 业务分类
            points: 积分Change数量
            **kwargs: 其他可选参数
            
        Returns:
            TenantUserPoints: 创建的积分记录
        """
        # 计算余额
        balance_before = tenant_user_profile.total_points
        balance_after = balance_before + points
        
        if balance_after < 0:
            raise ValueError(f"积分余额不足: current{balance_before}, Change{points}")
        
        # 创建记录
        record = cls.objects.create(
            tenant_user_profile=tenant_user_profile,
            tenant=tenant_user_profile.tenant,
            member=tenant_user_profile.member,
            point_type=point_type,
            category=category,
            points=points,
            balance_before=balance_before,
            balance_after=balance_after,
            tenant_multiplier=tenant_user_profile.points_multiplier,
            **kwargs
        )
        
        return record
    
    @classmethod
    def get_points_summary(cls, tenant_user_profile, days=30):
        """
        获取积分统计摘要
        
        Args:
            tenant_user_profile: 租户用户档案
            days: 统计天数
            
        Returns:
            dict: 积分统计数据
        """
        from django.db.models import Sum, Count
        from django.utils import timezone
        from datetime import timedelta
        
        start_date = timezone.now() - timedelta(days=days)
        
        queryset = cls.objects.filter(
            tenant_user_profile=tenant_user_profile,
            created_at__gte=start_date
        )
        
        # 按类型统计
        earn_points = queryset.filter(point_type='earn').aggregate(
            total=Sum('points'), count=Count('id')
        )
        spend_points = queryset.filter(point_type='spend').aggregate(
            total=Sum('points'), count=Count('id')
        )
        
        # 按分类统计
        category_stats = queryset.values('category').annotate(
            total_points=Sum('points'),
            record_count=Count('id')
        ).order_by('-total_points')
        
        return {
            'period_days': days,
            'earned': {
                'total_points': abs(earn_points['total'] or 0),
                'record_count': earn_points['count']
            },
            'spent': {
                'total_points': abs(spend_points['total'] or 0),
                'record_count': spend_points['count']
            },
            'net_change': (earn_points['total'] or 0) + (spend_points['total'] or 0),
            'category_breakdown': list(category_stats)
        }


class UserTypeTag(models.Model):
    """
    用户标签定义表，定义不同类型的用户标签（如VIP、企业用户、教育用户等）
    
    这个表定义标签的基础信息和权限配置，实际的用户标签关联通过TenantUserTypeTag管理
    """
    
    TAG_TYPE_CHOICES = [
        ('vip', 'VIP用户'),
        ('enterprise', '企业用户'),
        ('education', '教育用户'),
        ('developer', '开发者'),
        ('partner', '合作伙伴'),
        ('trial', '试用用户'),
        ('custom', '自定义'),
    ]
    
    # 应用隔离作用域（tenant=None & application=None 表示全局预置模板）
    tenant = models.ForeignKey(
        'tenants.Tenant',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='user_type_tags',
        verbose_name=_("关联租户")
    )
    application = models.ForeignKey(
        'applications.Application',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='user_type_tags',
        verbose_name=_("关联应用")
    )
    scope_key = models.CharField(_("作用域键"), max_length=64, default='global', db_index=True)

    tag_name = models.CharField(_("标签名称"), max_length=50)
    tag_code = models.CharField(_("标签代码"), max_length=40)
    tag_type = models.CharField(_("标签类型"), max_length=20, choices=TAG_TYPE_CHOICES)
    
    # 标签显示
    tag_color = models.CharField(_("标签颜色"), max_length=7, default="#007bff")  # 十六进制颜色
    tag_icon = models.CharField(_("标签图标"), max_length=100, blank=True)
    tag_description = models.TextField(_("标签描述"), blank=True)
    
    # 权限配置（旧版租户级兼容 + 新版应用级结构化能力授权）
    permission_modifiers = models.JSONField(_("权限修改器"), default=dict, blank=True)
    quota_modifiers = models.JSONField(_("配额修改器"), default=dict, blank=True)
    feature_grants_json = models.JSONField(
        _("应用能力授权列表"),
        default=list,
        blank=True,
        help_text=_(
            "格式: [{'feature_code':'...', 'is_enabled': true, 'quota_limit': -1, "
            "'quota_period': 'daily', 'quota_multiplier': 2.0, 'params_json': {}}]"
        )
    )
    points_multiplier = models.DecimalField(
        _("VIP积分倍率"),
        max_digits=4,
        decimal_places=2,
        default=Decimal('1.00'),
        validators=[MinValueValidator(Decimal('0.01'))]
    )
    
    # 价格配置 (用于付费标签如VIP)
    price_config = models.JSONField(_("价格配置"), default=dict, blank=True)
    
    # 期限配置
    default_duration_days = models.PositiveIntegerField(_("默认有效期天数"), null=True, blank=True)
    max_duration_days = models.PositiveIntegerField(_("最大有效期天数"), null=True, blank=True)
    
    # 标签等级
    tag_level = models.PositiveIntegerField(_("标签等级"), default=1)  # 用于标签优先级排序
    
    # 状态管理
    is_active = models.BooleanField(_("是否启用"), default=True)
    is_assignable = models.BooleanField(_("是否可分配"), default=True)
    requires_payment = models.BooleanField(_("是否需要付费"), default=False)
    
    # 审计字段
    created_at = models.DateTimeField(_("创建时间"), auto_now_add=True)
    updated_at = models.DateTimeField(_("更新时间"), auto_now=True)
    
    class Meta:
        db_table = 'user_type_tag'
        verbose_name = _('用户标签定义')
        verbose_name_plural = _('用户标签定义')
        ordering = ['-tag_level', 'tag_name']
        constraints = [
            models.UniqueConstraint(
                fields=['scope_key', 'tag_code'],
                name='uniq_user_type_tag_scope_code'
            ),
        ]
        indexes = [
            models.Index(fields=['tag_type', 'is_active'], name='idx_user_type_tag_type_active'),
            models.Index(fields=['is_active', 'is_assignable'], name='idx_user_type_tag_assignable'),
            models.Index(fields=['tenant', 'application', 'is_active'], name='idx_utt_tenant_app_act'),
        ]
    
    def compute_scope_key(self) -> str:
        if self.tenant_id and self.application_id:
            return f"t{self.tenant_id}:a{self.application_id}"
        if self.tenant_id:
            return f"t{self.tenant_id}"
        return "global"

    def save(self, *args, **kwargs):
        if self.application_id and not self.tenant_id:
            self.tenant_id = self.application.tenant_id
        self.scope_key = self.compute_scope_key()
        super().save(*args, **kwargs)

    def __str__(self):
        prefix = f"[{self.scope_key}] " if self.scope_key != 'global' else ""
        return f"{prefix}{self.tag_name} ({self.tag_code})"
    
    def get_permission_value(self, permission_key, default=None):
        """
        获取权限修改器值
        
        Args:
            permission_key: 权限键名
            default: 默认值
            
        Returns:
            权限值
        """
        return self.permission_modifiers.get(permission_key, default)
    
    def get_quota_multiplier(self, quota_key, default=1.0):
        """
        获取配额倍数
        
        Args:
            quota_key: 配额键名
            default: 默认倍数
            
        Returns:
            配额倍数
        """
        return self.quota_modifiers.get(quota_key, default)
    
    def get_price(self, currency='CNY'):
        """
        获取标签价格
        
        Args:
            currency: 货币类型
            
        Returns:
            price: 价格，None表示免费
        """
        if not self.requires_payment:
            return None
        
        prices = self.price_config.get('prices', {})
        return prices.get(currency)


class TenantUserTypeTag(models.Model):
    """
    租户用户标签关联表，管理用户在特定租户下的标签关联关系
    
    支持完整的VIP期限管理，包括过期时间、宽限期、自动续期等功能
    """
    
    GRANT_METHOD_CHOICES = [
        ('payment', '付费获得'),
        ('manual', '手动授予'),
        ('auto', '自动授予'),
        ('promotion', '促销活动'),
        ('migration', '数据迁移'),
    ]
    
    STATUS_CHOICES = [
        ('active', '有效'),
        ('expired', '已过期'),
        ('suspended', '已暂停'),
        ('cancelled', '已取消'),
        ('grace_period', '宽限期'),
    ]
    
    # 关联信息
    tenant_user_profile = models.ForeignKey(
        TenantUserProfile, 
        on_delete=models.CASCADE,
        related_name='user_tags',
        verbose_name=_("租户用户档案")
    )
    tag = models.ForeignKey(
        UserTypeTag, 
        on_delete=models.CASCADE,
        verbose_name=_("用户标签")
    )
    tenant = models.ForeignKey(
        'tenants.Tenant', 
        on_delete=models.CASCADE, 
        verbose_name=_("租户")  # 冗余字段
    )
    member = models.ForeignKey(
        'users.Member', 
        on_delete=models.CASCADE, 
        verbose_name=_("成员")  # 冗余字段
    )
    application = models.ForeignKey(
        'applications.Application',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='member_vip_tags',
        verbose_name=_("关联应用")
    )
    app_account = models.ForeignKey(
        'AppUserPointsAccount',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='vip_tags',
        verbose_name=_("关联应用积分账户")
    )
    scope_key = models.CharField(_("作用域键"), max_length=32, default='tenant')
    
    # 授予信息
    granted_at = models.DateTimeField(_("授予时间"), auto_now_add=True)
    granted_by_id = models.PositiveBigIntegerField(_("授予人ID"), null=True, blank=True)
    grant_reason = models.TextField(_("授予原因"), blank=True)
    grant_method = models.CharField(_("授予方式"), max_length=20, choices=GRANT_METHOD_CHOICES)
    
    # VIP期限管理
    expires_at = models.DateTimeField(_("过期时间"), null=True, blank=True)
    original_duration_days = models.PositiveIntegerField(_("原始有效期天数"), null=True, blank=True)
    extended_days = models.PositiveIntegerField(_("延期天数"), default=0)
    auto_renewal = models.BooleanField(_("是否自动续期"), default=False)
    renewal_count = models.PositiveIntegerField(_("续期次数"), default=0)
    
    # 期限计算辅助字段
    grace_period_days = models.PositiveIntegerField(_("宽限期天数"), default=0)
    reminder_sent_at = models.DateTimeField(_("过期提醒发送时间"), null=True, blank=True)
    renewal_reminder_sent = models.BooleanField(_("是否已发送续期提醒"), default=False)
    
    # 使用统计
    last_used_at = models.DateTimeField(_("最后使用时间"), null=True, blank=True)
    usage_count = models.PositiveIntegerField(_("使用次数"), default=0)
    benefits_used = models.JSONField(_("已使用的福利记录"), default=dict, blank=True)
    
    # 支付信息（用于VIP等付费标签）
    payment_id = models.PositiveBigIntegerField(_("关联的支付记录ID"), null=True, blank=True)
    payment_amount = models.DecimalField(_("支付金额"), max_digits=10, decimal_places=2, null=True, blank=True)
    payment_currency = models.CharField(_("支付货币"), max_length=3, default='CNY')
    
    # 状态管理
    is_active = models.BooleanField(_("是否有效"), default=True)
    status = models.CharField(_("状态"), max_length=20, choices=STATUS_CHOICES, default='active')
    
    # 备注信息
    notes = models.TextField(_("备注信息"), blank=True)
    metadata = models.JSONField(_("扩展元数据"), default=dict, blank=True)
    
    # 审计字段
    created_at = models.DateTimeField(_("创建时间"), auto_now_add=True)
    updated_at = models.DateTimeField(_("更新时间"), auto_now=True)
    
    class Meta:
        db_table = 'tenant_user_type_tag'
        verbose_name = _('租户用户标签关联')
        verbose_name_plural = _('租户用户标签关联')
        constraints = [
            models.UniqueConstraint(
                fields=['tenant', 'scope_key', 'member', 'tag'],
                condition=models.Q(is_active=True),
                name='unique_active_tenant_scope_member_tag'
            ),
            models.CheckConstraint(
                condition=models.Q(expires_at__isnull=True) | models.Q(expires_at__gt=models.F('granted_at')),
                name='valid_expiry'
            ),
            models.CheckConstraint(
                condition=models.Q(original_duration_days__isnull=True) | models.Q(original_duration_days__gt=0),
                name='valid_duration'
            ),
            models.CheckConstraint(
                condition=models.Q(payment_amount__isnull=True) | models.Q(payment_amount__gte=0),
                name='valid_payment_amount'
            ),
        ]
        indexes = [
            models.Index(
                fields=['tenant_user_profile', 'is_active'], 
                name='tutt_profile'
            ),
            models.Index(
                fields=['tenant', 'member', 'is_active'], 
                name='tutt_tenant_member'
            ),
            models.Index(
                fields=['tenant', 'application', 'member', 'is_active'],
                name='tutt_tenant_app_member'
            ),
            models.Index(
                fields=['tenant', 'expires_at', 'is_active'],
                name='tutt_expires'
            ),
            models.Index(
                fields=['payment_id'],
                name='tutt_payment'
            ),
            models.Index(
                fields=['tenant', 'auto_renewal', 'expires_at'],
                name='tutt_renewal'
            ),
        ]
    
    def __str__(self):
        member_name = self.member.username if self.member else "Unknown"
        tenant_name = self.tenant.name if self.tenant else "Unknown"
        tag_name = self.tag.tag_name if self.tag else "Unknown"
        status_str = self.get_status_display()
        return f"{member_name}@{tenant_name} - {tag_name} ({status_str})"
    
    def save(self, *args, **kwargs):
        """重写保存方法，维护应用作用域键与业务逻辑"""
        is_new = self.pk is None
        self.scope_key = f"app:{self.application_id}" if self.application_id else "tenant"
        
        # 新建时记录日志
        if is_new:
            logger.info(
                f"授予标签: {self.member.username}@{self.tenant.name} "
                f"[{self.scope_key}] 获得 {self.tag.tag_name} 标签 ({self.grant_method})"
            )
        
        super().save(*args, **kwargs)
    
    def calculate_vip_status(self):
        """
        计算VIP状态
        
        Returns:
            dict: VIP状态信息
        """
        now = timezone.now()
        
        # 1. 检查基础过期时间
        if not self.expires_at:
            return {
                'status': 'permanent',
                'is_active': True,
                'days_remaining': None,
                'grace_period_remaining': None
            }
        
        expires_at = self.expires_at
        
        # 2. 未过期
        if now < expires_at:
            days_remaining = (expires_at - now).days
            return {
                'status': 'active',
                'is_active': True,
                'days_remaining': days_remaining,
                'expires_at': expires_at,
                'needs_renewal_reminder': days_remaining <= 7  # 7天内提醒续费
            }
        
        # 3. 已过期，检查宽限期
        grace_period_end = expires_at + timedelta(days=self.grace_period_days)
        
        if now <= grace_period_end:
            grace_days_remaining = (grace_period_end - now).days
            return {
                'status': 'grace_period',
                'is_active': True,  # 宽限期内仍可使用
                'days_remaining': 0,
                'grace_period_remaining': grace_days_remaining,
                'expires_at': expires_at,
                'grace_period_end': grace_period_end
            }
        
        # 4. 彻底过期
        return {
            'status': 'expired',
            'is_active': False,
            'days_remaining': 0,
            'grace_period_remaining': 0,
            'expired_days': (now - grace_period_end).days
        }
    
    def extend_period(self, extend_days, reason=""):
        """
        延长标签期限
        
        Args:
            extend_days: 延长天数
            reason: 延长原因
        """
        if extend_days <= 0:
            raise ValueError("Extension days must be greater than 0")
        
        if self.expires_at:
            # 从current过期时间延长
            self.expires_at = self.expires_at + timedelta(days=extend_days)
        else:
            # 永久标签设置过期时间
            self.expires_at = timezone.now() + timedelta(days=extend_days)
        
        self.extended_days = self.extended_days + extend_days
        self.notes = f"{self.notes}\n{timezone.now().strftime('%Y-%m-%d')}: 延长{extend_days}天 - {reason}".strip()
        
        self.save()
        
        logger.info(
            f"延长标签期限: {self.member.username}@{self.tenant.name} "
            f"{self.tag.tag_name} 延长{extend_days}天 - {reason}"
        )
    
    def setup_auto_renewal(self, payment_method_id):
        """
        设置自动续期
        
        Args:
            payment_method_id: 支付方式ID
        """
        self.auto_renewal = True
        if not self.metadata:
            self.metadata = {}
        self.metadata['auto_renewal_payment_method'] = payment_method_id
        
        self.save()
        
        logger.info(
            f"设置自动续期: {self.member.username}@{self.tenant.name} "
            f"{self.tag.tag_name} 设置自动续期"
        )
    
    def cancel_auto_renewal(self):
        """取消自动续期"""
        self.auto_renewal = False
        if self.metadata and 'auto_renewal_payment_method' in self.metadata:
            del self.metadata['auto_renewal_payment_method']
        
        self.save()
        
        logger.info(
            f"取消自动续期: {self.member.username}@{self.tenant.name} "
            f"{self.tag.tag_name} 取消自动续期"
        )
    
    def record_usage(self, benefit_type="", description=""):
        """
        记录标签使用
        
        Args:
            benefit_type: 福利类型
            description: 使用描述
        """
        self.last_used_at = timezone.now()
        self.usage_count += 1
        
        if benefit_type:
            if not self.benefits_used:
                self.benefits_used = {}
            
            if benefit_type not in self.benefits_used:
                self.benefits_used[benefit_type] = []
            
            self.benefits_used[benefit_type].append({
                'used_at': timezone.now().isoformat(),
                'description': description
            })
        
        self.save()
    
    def is_in_grace_period(self):
        """检查是否在宽限期内"""
        if not self.expires_at:
            return False
        
        now = timezone.now()
        if now <= self.expires_at:
            return False  # 还没过期
        
        grace_period_end = self.expires_at + timedelta(days=self.grace_period_days)
        return now <= grace_period_end


class ApplicationUserLevel(models.Model):
    """
    应用专属积分等级定义表
    每个应用拥有独立的积分阶梯配置和特权体系
    """
    tenant = models.ForeignKey(
        'tenants.Tenant',
        on_delete=models.CASCADE,
        verbose_name=_("关联租户")
    )
    application = models.ForeignKey(
        'applications.Application',
        on_delete=models.CASCADE,
        related_name='points_levels',
        verbose_name=_("关联应用")
    )
    level_name = models.CharField(_("等级名称"), max_length=50)
    level_code = models.CharField(_("等级代码"), max_length=50)
    level_order = models.PositiveIntegerField(_("等级序号"))
    
    min_points = models.PositiveIntegerField(_("最低积分门槛"), default=0)
    max_points = models.PositiveIntegerField(_("最高积分上限"), null=True, blank=True)
    
    icon = models.CharField(_("等级图标"), max_length=255, blank=True, null=True, help_text=_("图标相对路径或URL"))
    level_color = models.CharField(_("等级颜色"), max_length=7, default="#999999")
    level_description = models.TextField(_("等级描述"), blank=True)
    
    permissions = models.JSONField(_("功能权限配置"), default=dict, blank=True)
    quota_config = models.JSONField(_("配额配置"), default=dict, blank=True)
    points_multiplier = models.DecimalField(
        _("等级积分倍率"),
        max_digits=4,
        decimal_places=2,
        default=Decimal('1.00'),
        validators=[MinValueValidator(Decimal('0.01'))]
    )
    badge_config = models.JSONField(_("徽章展示配置"), default=dict, blank=True)
    allow_auto_downgrade = models.BooleanField(_("允许从此等级自动降级"), default=False)
    
    is_active = models.BooleanField(_("是否启用"), default=True)
    is_default = models.BooleanField(_("是否初始等级"), default=False)
    default_slot = models.CharField(_("默认等级唯一槽位"), max_length=16, null=True, blank=True)
    
    created_at = models.DateTimeField(_("创建时间"), auto_now_add=True)
    updated_at = models.DateTimeField(_("更新时间"), auto_now=True)

    class Meta:
        db_table = 'points_application_user_level'
        verbose_name = _('应用专属积分等级')
        verbose_name_plural = _('应用专属积分等级')
        ordering = ['application', 'level_order']
        constraints = [
            models.UniqueConstraint(
                fields=['application', 'level_order'],
                name='unique_app_level_order'
            ),
            models.UniqueConstraint(
                fields=['application', 'level_code'],
                name='unique_app_level_code'
            ),
            models.CheckConstraint(
                condition=models.Q(min_points__gte=0),
                name='valid_app_level_min_points'
            ),
            models.CheckConstraint(
                condition=models.Q(max_points__isnull=True) | models.Q(max_points__gt=models.F('min_points')),
                name='valid_app_level_max_points'
            ),
            models.UniqueConstraint(
                fields=['tenant', 'application', 'default_slot'],
                name='uniq_app_level_default_slot'
            ),
        ]
        indexes = [
            models.Index(fields=['application', 'is_active', 'level_order'], name='idx_app_lvl_active_ord'),
            models.Index(fields=['tenant', 'application'], name='idx_app_lvl_tenant_app'),
        ]

    def __str__(self):
        app_name = self.application.name if self.application else "App"
        return f"{app_name} - {self.level_name} (Order: {self.level_order})"

    def save(self, *args, **kwargs):
        if self.is_default:
            self.default_slot = 'DEFAULT'
            ApplicationUserLevel.objects.filter(
                application=self.application,
                is_default=True
            ).exclude(pk=self.pk).update(is_default=False, default_slot=None)
        else:
            self.default_slot = None
        super().save(*args, **kwargs)

    def is_points_in_range(self, points):
        if points < self.min_points:
            return False
        if self.max_points is not None and points > self.max_points:
            return False
        return True


class AppUserPointsAccount(models.Model):
    """
    应用级用户积分账户表
    记录Member在特定Application下的积分余额与专属等级
    """
    tenant_user_profile = models.ForeignKey(
        TenantUserProfile,
        on_delete=models.CASCADE,
        related_name='app_points_accounts',
        verbose_name=_("租户用户档案")
    )
    application = models.ForeignKey(
        'applications.Application',
        on_delete=models.CASCADE,
        related_name='user_points_accounts',
        verbose_name=_("关联应用")
    )
    tenant = models.ForeignKey(
        'tenants.Tenant',
        on_delete=models.CASCADE,
        verbose_name=_("关联租户")
    )
    member = models.ForeignKey(
        'users.Member',
        on_delete=models.CASCADE,
        verbose_name=_("关联成员")
    )
    
    total_points = models.PositiveIntegerField(_("总积分"), default=0)
    available_points = models.PositiveIntegerField(_("可用积分"), default=0)
    points_earned_total = models.PositiveIntegerField(_("历史获得总积分"), default=0)
    points_spent_total = models.PositiveIntegerField(_("历史消费总积分"), default=0)
    points_expired_total = models.PositiveIntegerField(_("历史过期总积分"), default=0)
    points_multiplier = models.DecimalField(
        _("账户积分倍率覆盖"),
        max_digits=4,
        decimal_places=2,
        default=Decimal('1.00'),
        validators=[MinValueValidator(Decimal('0.01'))]
    )
    entitlement_version = models.PositiveBigIntegerField(_("权益版本号(缓存失效锚点)"), default=1)
    level_locked_until = models.DateTimeField(_("等级锁定截止时间"), null=True, blank=True)
    
    current_level = models.ForeignKey(
        ApplicationUserLevel,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='account_holders',
        verbose_name=_("当前应用等级")
    )
    level_updated_at = models.DateTimeField(_("等级更新时间"), null=True, blank=True)
    
    is_enabled = models.BooleanField(_("是否启用积分"), default=True)
    last_points_update = models.DateTimeField(_("最后积分变动时间"), null=True, blank=True)
    
    created_at = models.DateTimeField(_("创建时间"), auto_now_add=True)
    updated_at = models.DateTimeField(_("更新时间"), auto_now=True)

    class Meta:
        db_table = 'points_app_user_points_account'
        verbose_name = _('应用用户积分账户')
        verbose_name_plural = _('应用用户积分账户')
        ordering = ['-total_points', '-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['tenant', 'application', 'member'],
                name='unique_tenant_app_member_account'
            ),
            models.CheckConstraint(
                condition=models.Q(total_points__gte=0) & models.Q(available_points__gte=0),
                name='valid_app_account_points'
            ),
            models.CheckConstraint(
                condition=models.Q(available_points__lte=models.F('total_points')),
                name='valid_app_account_available_points'
            ),
        ]
        indexes = [
            models.Index(fields=['tenant', 'application'], name='idx_app_acct_tenant_app'),
            models.Index(fields=['tenant', 'member'], name='idx_app_acct_tenant_member'),
            models.Index(fields=['member', 'application'], name='idx_app_acct_member_app'),
            models.Index(fields=['application', 'total_points'], name='idx_app_acct_app_points'),
            models.Index(fields=['current_level'], name='idx_app_acct_lvl'),
        ]

    def __str__(self):
        member_name = self.member.username if self.member else "Unknown"
        app_name = self.application.name if self.application else "Unknown"
        level_name = self.current_level.level_name if self.current_level else "无等级"
        return f"{member_name}@{app_name} - {self.available_points}可用/{self.total_points}总 ({level_name})"

    def check_level_upgrade(self):
        """检查并更新该应用下的等级"""
        new_level = ApplicationUserLevel.objects.filter(
            application=self.application,
            is_active=True,
            min_points__lte=self.total_points
        ).order_by('-level_order').first()
        
        if not new_level:
            new_level = ApplicationUserLevel.objects.filter(
                application=self.application,
                is_active=True,
                is_default=True
            ).first()

        if new_level != self.current_level:
            self.current_level = new_level
            self.level_updated_at = timezone.now()
            self.save(update_fields=['current_level', 'level_updated_at'])
            return True
        return False


class CheckinConfig(models.Model):
    """
    签到规则配置模型
    支持应用专属签到规则与租户全局签到规则（application 为空时表示全局）
    """
    CYCLE_MODE_CHOICES = [
        ('repeat', '周期循环重置'),
        ('cap', '封顶保持最高奖励'),
    ]

    tenant = models.ForeignKey(
        'tenants.Tenant',
        on_delete=models.CASCADE,
        related_name='checkin_configs',
        verbose_name=_("关联租户")
    )
    application = models.ForeignKey(
        'applications.Application',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='checkin_configs',
        verbose_name=_("关联应用")
    )
    scope_key = models.CharField(_("作用域键"), max_length=32, default='tenant')
    name = models.CharField(_("规则名称"), max_length=100, default="每日签到奖励")
    cycle_days = models.PositiveIntegerField(_("周期天数"), default=7)
    cycle_mode = models.CharField(
        _("周期结算模式"),
        max_length=20,
        choices=CYCLE_MODE_CHOICES,
        default='repeat'
    )
    reward_ladder = models.JSONField(
        _("阶梯奖励配置"),
        default=list,
        blank=True,
        help_text=_("每日奖励列表，如 [{'day': 1, 'points': 10}, ...]")
    )
    allow_recheckin = models.BooleanField(_("是否允许补签"), default=False)
    recheckin_cost = models.PositiveIntegerField(_("补签扣除积分"), default=50)
    is_active = models.BooleanField(_("是否启用"), default=True)

    created_at = models.DateTimeField(_("创建时间"), auto_now_add=True)
    updated_at = models.DateTimeField(_("更新时间"), auto_now=True)

    class Meta:
        db_table = 'points_checkin_config'
        verbose_name = _('签到规则配置')
        verbose_name_plural = _('签到规则配置')
        constraints = [
            models.UniqueConstraint(
                fields=['tenant', 'scope_key'],
                name='uniq_checkin_cfg_tenant_scope'
            ),
        ]
        indexes = [
            models.Index(fields=['tenant', 'application'], name='idx_checkin_cfg_tenant_app'),
            models.Index(fields=['tenant', 'is_active'], name='idx_checkin_cfg_tenant_act'),
        ]

    def save(self, *args, **kwargs):
        self.scope_key = f"app:{self.application_id}" if self.application_id else "tenant"
        super().save(*args, **kwargs)

    def __str__(self):
        target = self.application.name if self.application else "租户全局"
        return f"{self.tenant.name} - {target} - {self.name} ({self.cycle_days}天周期)"

    @classmethod
    def get_default_ladder(cls):
        """生成默认的 7 天递增阶梯奖励"""
        return [
            {"day": 1, "points": 10, "label": "第1天"},
            {"day": 2, "points": 15, "label": "第2天"},
            {"day": 3, "points": 20, "label": "第3天"},
            {"day": 4, "points": 25, "label": "第4天"},
            {"day": 5, "points": 30, "label": "第5天"},
            {"day": 6, "points": 40, "label": "第6天"},
            {"day": 7, "points": 100, "label": "满签大礼包"},
        ]

    def get_points_for_day(self, day_number: int) -> int:
        """根据连续天数计算应当获得的积分数"""
        ladder = self.reward_ladder if self.reward_ladder else self.get_default_ladder()
        ladder_dict = {item.get('day'): item.get('points', 0) for item in ladder if isinstance(item, dict)}
        
        cycle = max(self.cycle_days, 1)
        if self.cycle_mode == 'repeat':
            effective_day = ((day_number - 1) % cycle) + 1
        else:
            effective_day = min(day_number, cycle)
            
        if effective_day in ladder_dict:
            return ladder_dict[effective_day]
        return ladder[-1].get('points', 10) if ladder else 10


class UserCheckinStreak(models.Model):
    """
    用户签到连续状态统计表
    每个用户在每个应用（或全局）下维护一条连续打卡记录
    """
    tenant = models.ForeignKey(
        'tenants.Tenant',
        on_delete=models.CASCADE,
        verbose_name=_("关联租户")
    )
    application = models.ForeignKey(
        'applications.Application',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='checkin_streaks',
        verbose_name=_("关联应用")
    )
    member = models.ForeignKey(
        'users.Member',
        on_delete=models.CASCADE,
        related_name='checkin_streaks',
        verbose_name=_("关联成员")
    )
    scope_key = models.CharField(_("作用域键"), max_length=32, default='tenant')

    current_streak = models.PositiveIntegerField(_("当前连续签到天数"), default=0)
    max_streak = models.PositiveIntegerField(_("历史最高连续天数"), default=0)
    total_days = models.PositiveIntegerField(_("累计签到总天数"), default=0)
    last_checkin_date = models.DateField(_("最后签到日期"), null=True, blank=True)

    created_at = models.DateTimeField(_("创建时间"), auto_now_add=True)
    updated_at = models.DateTimeField(_("更新时间"), auto_now=True)

    class Meta:
        db_table = 'points_user_checkin_streak'
        verbose_name = _('用户签到连续状态')
        verbose_name_plural = _('用户签到连续状态')
        constraints = [
            models.UniqueConstraint(
                fields=['tenant', 'scope_key', 'member'],
                name='uniq_checkin_streak_tenant_scope_member'
            ),
        ]
        indexes = [
            models.Index(fields=['tenant', 'application', 'member'], name='idx_chk_strk_tam'),
            models.Index(fields=['member', 'last_checkin_date'], name='idx_chk_strk_m_date'),
        ]

    def save(self, *args, **kwargs):
        self.scope_key = f"app:{self.application_id}" if self.application_id else "tenant"
        super().save(*args, **kwargs)

    def __str__(self):
        target = self.application.name if self.application else "全局"
        return f"{self.member.username}@{target}: 连续 {self.current_streak} 天, 累计 {self.total_days} 天"


class UserCheckinRecord(models.Model):
    """
    用户每日签到流水明细表
    记录每次实际签到打卡日志
    """
    tenant = models.ForeignKey(
        'tenants.Tenant',
        on_delete=models.CASCADE,
        verbose_name=_("关联租户")
    )
    application = models.ForeignKey(
        'applications.Application',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='checkin_records',
        verbose_name=_("关联应用")
    )
    member = models.ForeignKey(
        'users.Member',
        on_delete=models.CASCADE,
        related_name='checkin_records',
        verbose_name=_("关联成员")
    )
    scope_key = models.CharField(_("作用域键"), max_length=32, default='tenant')

    checkin_date = models.DateField(_("签到归属日期"), db_index=True)
    streak_day = models.PositiveIntegerField(_("连续签到序号(第N天)"))
    reward_points = models.PositiveIntegerField(_("奖励积分"))
    is_recheckin = models.BooleanField(_("是否补签"), default=False)
    extra_data = models.JSONField(_("额外信息"), default=dict, blank=True)

    created_at = models.DateTimeField(_("实际打卡时间"), auto_now_add=True)

    class Meta:
        db_table = 'points_user_checkin_record'
        verbose_name = _('用户签到记录')
        verbose_name_plural = _('用户签到记录')
        ordering = ['-checkin_date', '-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['tenant', 'scope_key', 'member', 'checkin_date'],
                name='uniq_checkin_rec_tenant_scope_member_date'
            ),
        ]
        indexes = [
            models.Index(fields=['tenant', 'application', 'checkin_date'], name='idx_chk_rec_tac_date'),
            models.Index(fields=['member', 'checkin_date'], name='idx_chk_rec_m_date'),
        ]

    def save(self, *args, **kwargs):
        self.scope_key = f"app:{self.application_id}" if self.application_id else "tenant"
        super().save(*args, **kwargs)

    def __str__(self):
        target = self.application.name if self.application else "全局"
        return f"{self.member.username}@{target} 于 {self.checkin_date} 签到第{self.streak_day}天 (+{self.reward_points}分)"


# Re-export the 10 new multi-app growth / entitlement / achievement / rule / event models
from .growth_models import (  # noqa: E402,F401
    AppGrowthConfig,
    AppFeatureDefinition,
    AppLevelEntitlement,
    AppAchievementDefinition,
    AppPointsRule,
    MemberAppAchievement,
    MemberAppEntitlementGrant,
    MemberAppQuotaUsage,
    MemberAppResourceAccess,
    PointsBehaviorEvent,
)


