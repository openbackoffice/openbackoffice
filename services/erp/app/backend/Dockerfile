FROM python:3.11-slim

# A log line that is still sitting in a buffer when the process dies was never
# written (Session HRT, block A). Python's stderr is line-buffered since 3.9, so
# the application logger — `logging.basicConfig` writes to stderr — was already
# safe. uvicorn's OWN handlers write to stdout, which is block-buffered when it
# is a pipe rather than a terminal, i.e. always in a container. So every access
# line sat in a 4-8 KB buffer waiting for company.
#
# That matters here and not in the abstract: the leading theory for the 520 of
# 2026-08-12 is a worker that dies inside a C extension without unwinding. Such
# a process flushes nothing, and the last lines before the fall are exactly the
# ones worth reading. One env var, no runtime cost, and it applies to anything
# else the image ever runs (alembic, scripts/, a shell).
ENV PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq-dev gcc \
    libpango-1.0-0 libpangocairo-1.0-0 libgdk-pixbuf-2.0-0 libcairo2 \
    libffi-dev shared-mime-info fontconfig \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# MEET-2: speaker separation models (~33 MB), checksum-pinned, OUTSIDE /app so
# the dev bind mount of ./backend does not hide them. Own layer before
# `COPY . .`, so a code change does not download them again.
COPY scripts/fetch_meeting_models.py /tmp/fetch_meeting_models.py
RUN python /tmp/fetch_meeting_models.py /opt/bf2-models/diarization && rm /tmp/fetch_meeting_models.py

COPY . .

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
