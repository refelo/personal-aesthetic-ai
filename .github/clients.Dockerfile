FROM python:3.13-bookworm
COPY tools/check_clients.py /opt/check_clients.py
RUN python -I -B /opt/check_clients.py --prepare && \
    python -I -m pip install --only-binary=:all: --no-cache-dir mcp==1.30.0 Pillow==13.0.0
COPY run.py install.py RELEASE_MANIFEST.json LICENSE NOTICE.md /opt/release/
COPY personal_aesthetic_ai/ /opt/release/personal_aesthetic_ai/
COPY skills/ /opt/release/skills/
WORKDIR /tmp
USER 65534:65534
ENTRYPOINT ["python", "-I", "-B", "/opt/check_clients.py", "--check"]
