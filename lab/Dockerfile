FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_DEFAULT_TIMEOUT=100

WORKDIR /app

COPY requirements.txt .
RUN pip install --requirement requirements.txt

COPY target_app.py .

RUN useradd --create-home appuser
USER appuser

EXPOSE 8001

CMD ["uvicorn", "target_app:app", "--host", "0.0.0.0", "--port", "8001"]
