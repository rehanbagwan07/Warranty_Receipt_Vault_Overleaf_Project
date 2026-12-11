FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 FLASK_ENV=production
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt requirements-prod.txt ./
RUN pip install --no-cache-dir -r requirements-prod.txt
COPY . .
RUN useradd -m appuser && mkdir -p uploads/claims uploads/repairs uploads/appointments uploads/logos logs \
    && chown -R appuser /app && chmod +x docker-entrypoint.sh
USER appuser
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://localhost:8000/health')"
CMD ["./docker-entrypoint.sh"]
