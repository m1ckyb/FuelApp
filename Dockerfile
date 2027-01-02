# --- Builder Stage ---
FROM python:3.15-alpine AS builder

WORKDIR /app

# Install build dependencies
RUN apk add --no-cache \
    gcc \
    musl-dev \
    linux-headers \
    libffi-dev \
    curl \
    tzdata

# Install InfluxDB CLI with SHA-256 verification
RUN ARCH=$(uname -m) && \
    if [ "$ARCH" = "x86_64" ]; then \
        ARCH="amd64"; \
        EXPECTED_SHA="a266f304547463b6bc7886bf45e37d252bcc0ceb3156ab8d78c52561558fbfe6"; \
    elif [ "$ARCH" = "aarch64" ]; then \
        ARCH="arm64"; \
        EXPECTED_SHA="d5d09f5279aa32d692362cd096d002d787b3983868487e6f27379b1e205b4ba2"; \
    else \
        echo "Unsupported architecture: $ARCH" && exit 1; \
    fi && \
    TARBALL="/tmp/influxdb2-client.tar.gz" && \
    curl -fsSL "https://download.influxdata.com/influxdb/releases/influxdb2-client-2.7.3-linux-${ARCH}.tar.gz" -o "$TARBALL" && \
    echo "${EXPECTED_SHA}  ${TARBALL}" | sha256sum -c - && \
    tar xzf "$TARBALL" && \
    mv influx /usr/local/bin/ && \
    rm -f "$TARBALL"

# Install Python dependencies into a virtual env
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt


# --- Runner Stage ---
FROM python:3.15-alpine

WORKDIR /app

# Install runtime dependencies only
RUN apk add --no-cache \
    supervisor \
    curl \
    tzdata

# Copy virtual env from builder
COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Copy influx binary from builder
COPY --from=builder /usr/local/bin/influx /usr/local/bin/influx

# Copy application files (omit docs and dev scripts from runtime image)
COPY run.py .
COPY VERSION.txt .
COPY supervisord.conf /etc/supervisor/conf.d/supervisord.conf
COPY app/ ./app/
COPY templates/ ./templates/

# Create config directory
RUN mkdir -p /app/config

# Create non-root user (UID 1000 to match host user) and set ownership
RUN addgroup -S fuelapp && adduser -S fuelapp -G fuelapp -u 1000 && \
    chown -R fuelapp:fuelapp /app

# Set environment variables
ENV PYTHONUNBUFFERED=1

# Switch to non-root user
USER fuelapp

# Expose port for web UI
EXPOSE 5000

# Default command - run supervisor to manage processes
CMD ["/usr/bin/supervisord", "-c", "/etc/supervisor/conf.d/supervisord.conf"]
