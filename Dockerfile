FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 POETRY_VIRTUALENVS_CREATE=false
RUN pip install --no-cache-dir "poetry>=2,<3"

WORKDIR /srv
COPY pyproject.toml poetry.lock ./
RUN poetry install --only main --no-root --no-interaction && pip uninstall -y poetry

COPY app ./app
RUN useradd --uid 1000 --no-create-home mcp && mkdir /data && chown mcp /data && chmod 700 /data
USER mcp

ENV DATA_DIR=/data HOST=0.0.0.0 PORT=8000
EXPOSE 8000
CMD ["python", "-m", "app.cli", "serve"]
