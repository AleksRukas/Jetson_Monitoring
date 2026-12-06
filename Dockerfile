FROM python:3.10-slim-bookworm

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Install nvme-cli, sudo, and other dependencies
RUN apt-get update && apt-get install -y \
    nvme-cli \
    sudo \
    && rm -rf /var/lib/apt/lists/*

# The config.yaml, .env, and monitor.py will be mounted via docker-compose or docker run
# Requires mounting: -v /run/jtop.sock:/run/jtop.sock
# NOTE: To read NVMe temperature, the container's user needs passwordless sudo access
# for the 'nvme' command. This must be configured on the host or in the image.
CMD ["python3", "-u", "monitor.py"]