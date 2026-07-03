# Email KB app image — retrieval API + ingestion pipeline.
# Python 3.10 (not 3.11+): talon pulls in cchardet, whose C extension needs the
# public longintrepr.h header that CPython removed in 3.11. 3.10 still ships it.
FROM python:3.10-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/hf-cache

WORKDIR /app

# Build deps: libpff-python (PST parsing) compiles bundled libpff from source.
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential python3-dev pkg-config \
    && rm -rf /var/lib/apt/lists/*

# Install torch from a selectable wheel index. Defaults to CPU-only so the CUDA
# mega-wheel isn't pulled by default; the GPU compose override passes the CUDA
# index (e.g. .../whl/cu121) via this build arg. See docker-compose.gpu.yml.
ARG TORCH_INDEX=https://download.pytorch.org/whl/cpu
RUN pip install --upgrade pip && \
    pip install "torch>=2.2" --index-url ${TORCH_INDEX}

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

EXPOSE 8080
# Default: serve the retrieval API. Ingestion is run via `docker compose run`.
CMD ["python", "-m", "email_kb.cli", "serve"]
