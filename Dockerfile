FROM python:3.10-slim-bullseye

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# The config.yaml, .env, and monitor.py will be mounted via docker-compose or docker run
# Requires mounting: -v /run/jtop.sock:/run/jtop.sock
CMD ["python3", "-u", "monitor.py"]