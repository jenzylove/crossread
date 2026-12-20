FROM python:3.12-alpine
WORKDIR /srv
COPY app/ /srv/app/
ENV PORT=8080 DATA_DIR=/data PYTHONUNBUFFERED=1
VOLUME /data
EXPOSE 8080
CMD ["python", "-u", "/srv/app/main.py"]
