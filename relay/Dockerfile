FROM python:3.13-alpine

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN addgroup -S relay && adduser -S -G relay relay
WORKDIR /app
COPY --chown=relay:relay server.py /app/server.py
USER relay:relay

EXPOSE 1080/tcp
ENTRYPOINT ["python", "/app/server.py"]
