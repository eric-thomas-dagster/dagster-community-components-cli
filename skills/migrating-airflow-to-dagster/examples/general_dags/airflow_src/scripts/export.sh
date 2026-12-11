#!/bin/bash
set -euo pipefail
echo "exporting $1"
gzip -c /data/exports/orders_$1.csv > /data/exports/orders_$1.csv.gz
