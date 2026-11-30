@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist "发布\连接纹理绘制器\连接纹理绘制器.exe" (
    start "" "发布\连接纹理绘制器\连接纹理绘制器.exe" %*
    exit /b
)
python main.py %*
if errorlevel 1 pause
