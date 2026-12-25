# Independent local NVR image; no inherited cloud-upload packages.
FROM alexxit/go2rtc:1.10.0@sha256:1908d097d1747e52abc5d17b337869d8bc7c3929938b7d26606550b23287752f AS streaming
FROM python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

LABEL org.opencontainers.image.title="Akealens"
LABEL org.opencontainers.image.description="Lightweight self-hosted video surveillance"
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DATA_DIR=/data TZ=Europe/Rome
WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates ffmpeg tzdata \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt constraints.txt /tmp/
RUN python -m pip install --no-cache-dir -c /tmp/constraints.txt -r /tmp/requirements.txt \
    && python -m pip check \
    && rm /tmp/requirements.txt
COPY --from=streaming /usr/local/bin/go2rtc /usr/local/bin/go2rtc
COPY requirements-camera.txt /tmp/requirements-camera.txt
RUN python -m venv /opt/akealens-camera \
    && /opt/akealens-camera/bin/python -m pip install --no-cache-dir -c /tmp/constraints.txt -r /tmp/requirements-camera.txt \
    && /opt/akealens-camera/bin/python -m pip check
COPY . /app/
RUN cd /app && /opt/akealens-camera/bin/python -c "from akealens.tapo_local.client import Camera"
# Fail the image build if the required runtime programs, libraries, or codecs are missing.
RUN sh /app/make_benchmark_fixture.sh /app/benchmark-fixture.mp4 \
    && sh /app/make_benchmark_fixture.sh /app/benchmark-fixture-2k.mp4 2560x1440 4000k \
    && python /app/fetch_hls.py \
    && python -c "import flask, waitress, cryptography, tzdata; from akealens.app import create_app" \
    && ffmpeg -hide_banner -encoders 2>/dev/null | grep -w libx264 \
    && ffmpeg -hide_banner -encoders 2>/dev/null | grep -w aac \
    && ffprobe -version \
    && /usr/local/bin/go2rtc -version
STOPSIGNAL SIGTERM
EXPOSE 8080 8081 8555/tcp 8555/udp
CMD ["python", "-u", "-m", "akealens", "run"]
