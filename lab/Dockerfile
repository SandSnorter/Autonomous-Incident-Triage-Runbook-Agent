FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN pip install "fastapi>=0.115.0" "uvicorn[standard]>=0.32.0" "asyncpg>=0.30.0"

COPY target_app.py .

RUN useradd --create-home appuser
USER appuser

EXPOSE 8001

CMD ["uvicorn", "target_app:app", "--host", "0.0.0.0", "--port", "8001"]
