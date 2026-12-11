"""Celery worker entrypoint (`celery -A app.celery_worker:celery worker`)."""
from app import create_app
from app.services.tasks import init_celery

flask_app = create_app()
celery = init_celery(flask_app)
