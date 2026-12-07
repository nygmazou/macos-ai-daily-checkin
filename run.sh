#!/bin/bash
# 用系统自带的 python3 跑，不需要装任何依赖
cd "$(dirname "$0")"
exec /usr/bin/python3 run.py "$@"
