ARG BUILD_FROM=python:3.12-slim
FROM ${BUILD_FROM}

WORKDIR /opt/tariff-optimizer

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY tariffs ./tariffs
COPY app ./app
COPY run.sh /run.sh
RUN chmod +x /run.sh

EXPOSE 8099

CMD ["/run.sh"]
