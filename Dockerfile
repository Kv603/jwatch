FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    JWATCH_DATA=/data JWATCH_CONFIG=/config/config.yaml \
    MIBS="" HOME=/home/jwatch SNMP_PERSISTENT_DIR=/tmp
RUN apt-get update && apt-get install -y --no-install-recommends snmptrapd ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt
ARG JWATCH_UID=1000
ARG JWATCH_GID=1000
# Reuse an existing numeric group (for example, Debian's users group).
RUN (getent group "$JWATCH_GID" >/dev/null || groupadd --gid "$JWATCH_GID" jwatch) \
    && useradd --create-home --no-log-init --uid "$JWATCH_UID" --gid "$JWATCH_GID" jwatch
COPY jwatch/ jwatch/
COPY monitor.py port-trap.py snmptrapd.conf ./
# Local builds preserve restrictive checkout modes. Compose can use any runtime UID.
RUN chmod 0755 /app /app/jwatch monitor.py port-trap.py \
    && chmod 0644 jwatch/*.py snmptrapd.conf
USER ${JWATCH_UID}:${JWATCH_GID}
EXPOSE 16200/udp
CMD ["python", "-m", "jwatch.runner", "listen"]
