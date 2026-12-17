FROM python:3.13-alpine
WORKDIR /opt/panel
RUN pip install --no-cache-dir "aiohttp>=3.14.3,<4"
COPY panel.py ui.py ./
COPY static ./static
USER 65534:65534
CMD ["python", "-B", "/opt/panel/panel.py"]
