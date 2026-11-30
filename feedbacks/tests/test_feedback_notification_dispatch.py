"""
验证反馈邮件通知在默认同步/线程池模式下的调度与容错逻辑：
1. TaskExecutor.execute_task 在 CELERY_ENABLED=False 时使用 .apply().get() 而非 .run()
2. _should_retry_task 在本地 eager/同步执行时返回 False，避免二次抛错
3. EmailService.send_new_feedback_notification 在 CELERY_ENABLED=False 时默认走后台线程池（不阻塞请求），
   仅在 EMAIL_SYNC_IN_REQUEST=True 时同步阻塞执行
4. 后台处理函数在执行前后（含异常场景）调用 close_old_connections()，防止线程池复用过期数据库连接
"""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, override_settings

from feedbacks import services
from feedbacks.tasks import _should_retry_task
from feedbacks.utils import RedisHealthChecker, TaskExecutor


class FeedbackNotificationDispatchTests(SimpleTestCase):
    @override_settings(CELERY_ENABLED=False)
    def test_execute_task_uses_apply_when_celery_disabled(self):
        fake_result = MagicMock()
        fake_result.get.return_value = {"status": "success"}

        fake_task = MagicMock()
        fake_task.__name__ = "send_new_feedback_notification"
        fake_task.apply.return_value = fake_result

        outcome = TaskExecutor.execute_task(fake_task, 42, flag=True)

        self.assertFalse(RedisHealthChecker.is_celery_enabled())
        fake_task.apply.assert_called_once_with(args=[42], kwargs={"flag": True})
        fake_result.get.assert_called_once_with(timeout=30)
        fake_task.run.assert_not_called()
        fake_task.delay.assert_not_called()
        self.assertEqual(outcome, {"mode": "sync", "result": {"status": "success"}})

    @override_settings(CELERY_ENABLED=False)
    def test_should_retry_task_false_when_celery_disabled(self):
        task = SimpleNamespace(request=SimpleNamespace(is_eager=False, called_directly=False))
        self.assertFalse(_should_retry_task(task))

    @override_settings(CELERY_ENABLED=True)
    def test_should_retry_task_respects_eager_and_worker_modes(self):
        eager_task = SimpleNamespace(request=SimpleNamespace(is_eager=True, called_directly=False))
        direct_task = SimpleNamespace(request=SimpleNamespace(is_eager=False, called_directly=True))
        worker_task = SimpleNamespace(request=SimpleNamespace(is_eager=False, called_directly=False))

        self.assertFalse(_should_retry_task(eager_task))
        self.assertFalse(_should_retry_task(direct_task))
        self.assertTrue(_should_retry_task(worker_task))

    @override_settings(CELERY_ENABLED=False, EMAIL_SYNC_IN_REQUEST=False)
    def test_send_new_feedback_notification_uses_thread_pool_even_when_celery_disabled(self):
        feedback = SimpleNamespace(
            id=101,
            application=SimpleNamespace(id=15, name="Ponics"),
        )
        config = SimpleNamespace(is_enabled=True)

        with (
            patch.object(services.FeedbackNotificationConfig.objects, "get", return_value=config),
            patch.object(services._email_thread_pool, "submit_email_task", return_value=MagicMock()) as submit_mock,
            patch.object(services, "_process_new_feedback_notification") as inline_mock,
        ):
            result = services.EmailService.send_new_feedback_notification(feedback)

        self.assertEqual(result, {"status": "submitted", "mode": "thread_pool"})
        submit_mock.assert_called_once()
        inline_mock.assert_not_called()

    @override_settings(CELERY_ENABLED=False, EMAIL_SYNC_IN_REQUEST=True)
    def test_send_new_feedback_notification_runs_inline_only_when_sync_in_request_enabled(self):
        feedback = SimpleNamespace(
            id=102,
            application=SimpleNamespace(id=15, name="Ponics"),
        )
        config = SimpleNamespace(is_enabled=True)

        with (
            patch.object(services.FeedbackNotificationConfig.objects, "get", return_value=config),
            patch.object(services._email_thread_pool, "submit_email_task") as submit_mock,
            patch.object(services, "_process_new_feedback_notification") as inline_mock,
        ):
            result = services.EmailService.send_new_feedback_notification(feedback)

        self.assertEqual(result, {"status": "completed", "mode": "sync"})
        inline_mock.assert_called_once_with(102, " (sync mode)")
        submit_mock.assert_not_called()

    def test_process_new_feedback_notification_closes_old_connections_on_error(self):
        with (
            patch.object(services, "close_old_connections") as close_mock,
            patch.object(services.TaskExecutor, "execute_task", side_effect=RuntimeError("boom")),
        ):
            services._process_new_feedback_notification(88, " (test)")

        self.assertEqual(close_mock.call_count, 2)

    def test_process_email_in_background_closes_old_connections_and_enables_fallback(self):
        reply = SimpleNamespace(feedback=SimpleNamespace(contact_email="user@qq.com"))

        with (
            patch.object(services, "close_old_connections") as close_mock,
            patch.object(services.FeedbackReply.objects, "select_related") as select_mock,
            patch.object(services.EmailValidator, "validate_and_log", return_value=True),
            patch.object(services.TaskExecutor, "execute_task", return_value={"mode": "sync"}) as exec_mock,
        ):
            select_mock.return_value.get.return_value = reply
            services._process_email_in_background("reply", 77, " (test)")

        self.assertEqual(close_mock.call_count, 2)
        exec_mock.assert_called_once_with(
            services.send_feedback_reply_email,
            77,
            fallback_to_sync=True,
        )
