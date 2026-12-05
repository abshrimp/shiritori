ARG PYTHON_IMAGE=python:3.12-slim
FROM ${PYTHON_IMAGE}
# Apply Debian security updates even when the upstream base image has not been rebuilt.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --with-new-pkgs \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt requirements.lock ./
RUN pip install --no-cache-dir -r requirements.txt -c requirements.lock && pip check
COPY app ./app
COPY static ./static
COPY tools/backup.py tools/maintenance.py tools/admin.py tools/restore.py tools/monitor.py tools/reload_dictionary.py tools/setup_dictionary.py /app/tools/
COPY deploy/dictionary-release.json /app/deploy/dictionary-release.json
RUN python tools/admin.py --help > /dev/null
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 1000:1000
EXPOSE 8000
CMD ["python", "-m", "app"]
