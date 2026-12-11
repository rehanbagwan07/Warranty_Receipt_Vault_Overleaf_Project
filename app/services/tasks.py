"""Optional Celery + Redis background task queue with synchronous fallback."""
import logging

logger = logging.getLogger(__name__)
celery_app = None


def init_celery(app):
    """Initialize Celery if installed and CELERY_BROKER_URL is configured."""
    global celery_app
    broker = app.config.get("CELERY_BROKER_URL")
    if not broker:
        return None
    try:
        from celery import Celery
    except ImportError:
        logger.info("Celery not installed; background jobs will run synchronously/via APScheduler.")
        return None

    c = Celery(
        app.import_name,
        broker=broker,
        backend=app.config.get("CELERY_RESULT_BACKEND") or broker,
    )
    c.conf.update(task_serializer="json", accept_content=["json"], result_serializer="json")

    class ContextTask(c.Task):
        def __call__(self, *args, **kwargs):
            with app.app_context():
                return self.run(*args, **kwargs)

    c.Task = ContextTask

    @c.task(name="wrv.send_reminders")
    def task_send_reminders():
        from .reminders import run_reminders
        return run_reminders(app)

    @c.task(name="wrv.retry_notifications")
    def task_retry_notifications():
        from .notifications import retry_failed_notifications
        return retry_failed_notifications(app)

    celery_app = c
    return c
