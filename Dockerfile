FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Dependencies first so code edits do not invalidate the layer.
COPY requirements.txt requirements-mcp.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-mcp.txt

COPY backend ./backend
COPY frontend ./frontend
COPY sample_data ./sample_data
COPY scripts ./scripts
COPY pytest.ini pyproject.toml ./

# Never run as root; ./data is a mounted volume owned by this user.
RUN useradd --create-home --uid 10001 lifeos \
 && mkdir -p /app/data \
 && chown -R lifeos:lifeos /app
USER lifeos

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status==200 else 1)"

CMD ["uvicorn", "backend.app.main:app", "--host", "0.0.0.0", "--port", "8000"]
