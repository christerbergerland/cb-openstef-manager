#!/bin/bash
docker stop openstef-manager 2>/dev/null; docker rm openstef-manager 2>/dev/null
docker run -d \
  --name openstef-manager \
  --network cb-shared \
  --restart unless-stopped \
  -p 5000:5000 \
  -e sql_db_host=openstef-mysql \
  -e sql_db_port=3306 \
  -e sql_db_username=root \
  -e sql_db_password=root \
  -e sql_db_database_name=tst_icarus \
  -e influxdb_host=http://openstef-reference-influxdb-1 \
  -e influxdb_port=8086 \
  -e influxdb_token=mytoken \
  -e influx_organization=myorg \
  -e api_url=http://openstef-nginx:80 \
  -e paths_mlflow_tracking_uri=http://mlflow:8099 \
  -e MLFLOW_TRACKING_URI=http://mlflow:8099 \
  -v /home/cb/openstef-manager-custom/app.py:/app/app.py:rw \
  -v /home/cb/openstef-manager-custom/index.html:/app/index.html:rw \
  -v /home/cb/openstef-manager-custom/start.sh:/app/start.sh:rw \
  -v /home/cb/openstef-manager-custom/make_prediction.py:/app/make_prediction.py:rw \
  -v /home/cb/openstef-manager-custom/openstef_se_patch.py:/app/openstef_se_patch.py:rw \
  -v /home/cb/openstef-reference/nginx/volumes/data:/app/nginx/volumes/data:rw \
  -v /home/cb/openstef-reference/nginx/volumes/data:/nginx/volumes/data:rw \
  ghcr.io/christerbergerland/cb-openstef-manager:latest
