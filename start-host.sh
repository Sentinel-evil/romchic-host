#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
python3 lan_pack_server.py --port 8080   --guard-config ../scripted-server/config/romchicguard/server.json   --guard-config ../waiting-server/config/romchicguard/server.json
