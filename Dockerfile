FROM python:3.12-slim

WORKDIR /app

# Install system dependencies
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        git \
        ca-certificates && \
    rm -rf /var/lib/apt/lists/*

# Install corporate CA certificate
COPY netskope-ca.pem /usr/local/share/ca-certificates/netskope-ca.crt

RUN update-ca-certificates

# Configure Python and uv to use system certificates
ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
ENV REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt
ENV UV_NATIVE_TLS=true

# Install uv
RUN pip install --no-cache-dir uv

# Copy dependency files
COPY pyproject.toml uv.lock ./

# Install main application dependencies
RUN uv sync --frozen --no-dev

# Install official dbt MCP in a separate environment
RUN uv venv /opt/dbt-mcp-official && \
    uv pip install \
        --python /opt/dbt-mcp-official/bin/python \
        "dbt-mcp==2.10.4"

# Copy application
COPY server.py ./

# Make both environments accessible
ENV PATH="/app/.venv/bin:/opt/dbt-mcp-official/bin:${PATH}"

# Cloud Run configuration
ENV PORT=8080
ENV PYTHONUNBUFFERED=1

EXPOSE 8080

# Start FastMCP HTTP server
CMD ["python", "server.py"]