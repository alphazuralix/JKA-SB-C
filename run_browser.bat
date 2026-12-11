@echo off
rem Starts the app from source. Needs Python 3.8+ from python.org.
cd /d "%~dp0"
where pyw >nul 2>nul && (start "" pyw -3 jka_server_browser.py & exit /b)
where pythonw >nul 2>nul && (start "" pythonw jka_server_browser.py & exit /b)
echo Python 3 is not installed. Get it from https://www.python.org/downloads/
echo or download the ready-made .exe from the Releases page instead.
pause
