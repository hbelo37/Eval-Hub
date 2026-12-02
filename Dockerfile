# Quality Hub server: API, frontend and SDK downloads in one container.
# Data lives in DATABASE_URL (Supabase Postgres); sign-in is Supabase Auth (see DEPLOY.md).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

COPY backend/requirements.txt backend/requirements.txt
RUN pip install --prefer-binary -r backend/requirements.txt

COPY backend/app backend/app
COPY frontend frontend
COPY sdk sdk
# the in-app "How to use" page reads these
COPY HOW_TO_USE.md RULES_FORMAT.md ./

# run as a normal user, not root
RUN useradd --create-home qh && mkdir -p /app/backend/data && chown -R qh /app
USER qh

WORKDIR /app/backend
EXPOSE 8100
# Render (and most hosts) set PORT; --proxy-headers so https links built from the request stay https
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8100} --proxy-headers --forwarded-allow-ips='*'"]
