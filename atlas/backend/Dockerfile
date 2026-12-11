FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
RUN useradd --create-home --uid 10001 atlas
COPY pyproject.toml ./
COPY atlas ./atlas
# Optional provider SDKs, e.g. --build-arg ATLAS_EXTRAS="[databento,ibkr]"
ARG ATLAS_EXTRAS=""
RUN pip install ".${ATLAS_EXTRAS}"
COPY alembic.ini ./
COPY migrations ./migrations
USER atlas
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health').status==200 else 1)"
CMD ["uvicorn", "--factory", "atlas.main:app_factory", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
