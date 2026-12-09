@echo off
chcp 65001 >nul
cd /d "%~dp0"
title BFindex 自动同步
python bfindex_sync.py %*
pause
