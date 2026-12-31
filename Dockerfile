# Independent local NVR image; no inherited cloud-upload packages.
FROM alexxit/go2rtc:1.11.0@sha256:9d36e11da12b098efae2342c50f11e4531874762f4b275151ddb23fe8f3e2a81 AS streaming
FROM golang@sha256:3e9fdd830830e9c6005d172aefd8a14aa1fd193c9975c6cb244b7810173f6d1a AS notices
COPY --from=streaming /usr/local/bin/go2rtc /go2rtc
COPY go-notices.sh /go-notices.sh
RUN sh /go-notices.sh

FROM python:3.15-slim-trixie@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a

LABEL org.opencontainers.image.title="Akealens"
LABEL org.opencontainers.image.description="Lightweight self-hosted video surveillance"
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DATA_DIR=/data
WORKDIR /app
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends ca-certificates ffmpeg tzdata \
    && rm -rf /var/lib/apt/lists/*
RUN --mount=type=bind,target=/build \
    python -m pip install --no-cache-dir --no-compile --require-hashes -r /build/bootstrap-pip.txt \
    && python -m pip install --no-cache-dir --no-compile -c /build/constraints.txt -r /build/requirements.txt \
    && python -m pip check \
    && python -m venv /opt/akealens-camera \
    && /opt/akealens-camera/bin/python -m pip install --no-cache-dir --no-compile --require-hashes -r /build/bootstrap-pip.txt \
    && /opt/akealens-camera/bin/python -m pip install --no-cache-dir --no-compile -c /build/constraints.txt -r /build/requirements-camera.txt \
    && /opt/akealens-camera/bin/python -m pip check
COPY --from=streaming /usr/local/bin/go2rtc /usr/local/bin/go2rtc
COPY akealens/ /app/akealens/
COPY recorder/ /app/recorder/
COPY akealens_storage/ /app/akealens_storage/
COPY tapo_web/ /app/tapo_web/
COPY licenses/ /app/licenses/
COPY requirements.txt requirements-camera.txt constraints.txt /app/
COPY --from=notices /notices/ /app/licenses/go/
COPY akealens_motion.py akealens_recorder.py camera_context.py camera_recovery.py camera_worker.py coverage_map.py durable_files.py event_receipt.py join_evidence.py motion_policy.py mp4_coverage.py recording_activity.py recording_buffer.py recording_stop.py recording_validation.py segment_clock.py timeline_index.py timeline_metadata.py /app/
RUN cd /app && /opt/akealens-camera/bin/python -c "from akealens.tapo_local.client import Camera"
# Fail the image build if the required runtime programs, libraries, or codecs are missing.
RUN --mount=type=bind,target=/build sh /build/make_benchmark_fixture.sh /app/benchmark-fixture.mp4 \
    && sh /build/make_benchmark_fixture.sh /app/benchmark-fixture-2k.mp4 2560x1440 4000k \
    && python /build/fetch_hls.py \
    && python -c "import aiohttp, flask, waitress, cryptography, tzdata; from akealens.app import create_app" \
    && ffmpeg -hide_banner -encoders 2>/dev/null | grep -w libx264 \
    && ffmpeg -hide_banner -encoders 2>/dev/null | grep -w aac \
    && ffprobe -version \
    && /usr/local/bin/go2rtc -version
ARG REVISION=local
LABEL org.opencontainers.image.version="1.1.0-rc.1" \
      org.opencontainers.image.revision="$REVISION" \
      org.opencontainers.image.source="https://github.com/akea-dev/akealens" \
      org.opencontainers.image.licenses="GPL-3.0-only"
STOPSIGNAL SIGTERM
EXPOSE 8080 8081 8555/tcp 8555/udp
CMD ["python", "-u", "-m", "akealens", "run"]
