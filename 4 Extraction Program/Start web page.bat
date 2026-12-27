@echo off
rem Starts the datasheet web page (web_app.py) in your browser. Close this window to stop it.
cd /d "%~dp0"
echo Starting the datasheet web page. It opens in your browser in a few seconds.
echo Close this window to stop it.
py -3 -m streamlit run web_app.py --server.address localhost --browser.gatherUsageStats false --theme.base light --client.toolbarMode minimal
pause
