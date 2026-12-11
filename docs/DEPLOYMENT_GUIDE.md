# Deployment, Operations, Backup & Recovery Guide

## 1. Local Development Setup
```bash
python -m venv venv
venv\Scripts\activate      # Windows (or: source venv/bin/activate on Linux/macOS)
pip install -r requirements-dev.txt
flask --app run db upgrade
flask --app run seed-admin
flask --app run seed-demo  # Development-only demo dataset
python run.py
```

## 2. Production Docker Compose Deployment
```bash
cp .env.example .env
# Edit .env: set a strong 32+ char SECRET_KEY, ADMIN_PASSWORD, POSTGRES_PASSWORD, and optional SMTP credentials
docker compose up -d --build
```
Services started by `docker-compose.yml`:
- `db` (PostgreSQL 16 with healthcheck & persistent `pgdata` volume)
- `redis` (Redis 7 for Celery broker & Flask-Limiter storage)
- `web` (Gunicorn WSGI server running `docker-entrypoint.sh`: runs `flask db upgrade`, `flask seed-admin`, serves port `8000`, Docker `HEALTHCHECK` on `/health`)
- `worker` (Celery worker for background reminder/notification jobs)
- `scheduler` (Daily `send-reminders` & `retry-notifications` runner)

## 3. Environment Variables
| Variable | Purpose | Production Requirement |
|---|---|---|
| `FLASK_ENV` | `production` or `development` | Set `production` |
| `SECRET_KEY` | Session, JWT, and HMAC signing key | Mandatory 32+ random chars (must not start with `dev-`) |
| `DATABASE_URL` | PostgreSQL / SQLite connection URI | `postgresql://vault:...@db:5432/vault` |
| `AUTO_CREATE_DB` | Auto `db.create_all()` on startup | Set `0` in production (use `flask db upgrade`) |
| `MAIL_SERVER`, `MAIL_PORT`, `MAIL_USERNAME`, `MAIL_PASSWORD`, `MAIL_FROM` | SMTP email delivery | Optional; in-app notifications work without SMTP |
| `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND` | Redis URLs for Celery | Optional; APScheduler/sync fallback when unset |
| `AI_DAMAGE_MODE`, `AI_DAMAGE_MODEL_PATH` | `local_cv`, `onnx`, or `demo` | Use `onnx` with a trained model file, or `local_cv` |

## 4. Backup & Recovery Instructions
### PostgreSQL Backup
```bash
docker compose exec db pg_dump -U vault vault > backup_$(date +%Y%m%d_%H%M%S).sql
```
### PostgreSQL Restore
```bash
cat backup_file.sql | docker compose exec -T db psql -U vault vault
```
### Private Uploads Volume Backup
```bash
docker run --rm -v wrv_uploads:/data -v $(pwd):/backup alpine tar czf /backup/uploads_backup.tar.gz -C /data .
```
