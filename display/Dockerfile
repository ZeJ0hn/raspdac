FROM arm64v8/python:3.12-alpine

WORKDIR /app

ADD requirements.txt /app

RUN apk update && apk add \
  py-pip \
  py-smbus \
  freetype-dev \
  jpeg-dev \
  ttf-dejavu \
  build-base \
  gcc \
  linux-headers \ 
  py-pillow && rm -rf /var/cache/apk/*

RUN pip install -r requirements.txt
ADD . /app/

CMD /bin/bash
