# Start the ReCore web console at http://localhost:8501
# It only listens on this PC, because it can control the VMs.
# It does not open a browser tab: keep one tab open at that address.
Set-Location $PSScriptRoot
$env:PYTHONDONTWRITEBYTECODE = '1'
& "$PSScriptRoot\myenv312\Scripts\python.exe" -m streamlit run gui\app.py `
    --server.headless true --server.address localhost --server.port 8501 --browser.gatherUsageStats false --client.toolbarMode minimal
