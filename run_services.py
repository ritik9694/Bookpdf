import os
import signal
import subprocess
import sys
import time

api = subprocess.Popen([sys.executable, "-m", "uvicorn", "studio_api:app", "--host", "0.0.0.0", "--port", os.environ.get("PORT", "8000")])
bot = subprocess.Popen([sys.executable, "main.py"])
try:
    while api.poll() is None and bot.poll() is None:
        time.sleep(2)
finally:
    for proc in (api, bot):
        if proc.poll() is None:
            proc.terminate()
    for proc in (api, bot):
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
