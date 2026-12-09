FROM python:3.12-slim AS build
WORKDIR /app
COPY pyproject.toml ./
COPY app ./app
COPY collectors ./collectors
COPY agents ./agents
RUN python -m venv /opt/ecia && /opt/ecia/bin/pip install --no-cache-dir .

FROM python:3.12-slim
ENV PATH="/opt/ecia/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN groupadd --system ecia && useradd --system --gid ecia --create-home ecia \
    && install -d -o ecia -g ecia /app/data
COPY --from=build /opt/ecia /opt/ecia
COPY alembic.ini ./
COPY app ./app
COPY agents ./agents
COPY collectors ./collectors
COPY database ./database
COPY config ./config
COPY dashboard ./dashboard
COPY scripts/docker-entrypoint.sh ./scripts/
USER ecia
EXPOSE 8000
CMD ["sh", "scripts/docker-entrypoint.sh", "api"]
