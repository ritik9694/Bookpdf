FROM python:3.9-slim-bookworm

WORKDIR .
COPY . .

RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc libffi-dev musl-dev ffmpeg aria2 \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir -r requirements.txt
CMD [ "python", "./main.py" ]
