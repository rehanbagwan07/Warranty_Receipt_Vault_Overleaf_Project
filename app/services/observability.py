"""Structured request logging, request IDs and security headers."""
import logging
import os
import time
import uuid
from logging.handlers import RotatingFileHandler
from flask import g, request

CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com https://cdn.jsdelivr.net; "
    "img-src 'self' data: blob:; "
    "frame-ancestors 'self'"
)


def init(app):
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    app.logger.setLevel(logging.INFO)
    if not app.config["TESTING"]:
        os.makedirs(app.config["LOG_DIR"], exist_ok=True)
        fh = RotatingFileHandler(os.path.join(app.config["LOG_DIR"], "app.log"), maxBytes=1_000_000, backupCount=5)
        fh.setFormatter(fmt)
        app.logger.addHandler(fh)

    @app.before_request
    def _start():
        g.rid, g.t0 = uuid.uuid4().hex[:8], time.time()

    @app.after_request
    def _finish(resp):
        resp.headers["X-Request-ID"] = getattr(g, "rid", "-")
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "SAMEORIGIN"
        resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        resp.headers["Content-Security-Policy"] = CSP
        if request.is_secure:
            resp.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        if not request.path.startswith("/static"):
            app.logger.info(
                "%s %s %s %dms rid=%s ip=%s",
                request.method,
                request.path,
                resp.status_code,
                (time.time() - getattr(g, "t0", time.time())) * 1000,
                getattr(g, "rid", "-"),
                request.remote_addr,
            )
        return resp
