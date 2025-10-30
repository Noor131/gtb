import os
import json
import threading
import subprocess
import sys
from flask import Flask

# 1. Recreate credentials.json and token.json from env vars

CREDENTIALS_ENV = os.getenv("CREDENTIALS_JSON")
TOKEN_ENV = os.getenv("TOKEN_JSON")

if CREDENTIALS_ENV:
    with open("credentials.json", "w") as f:
        f.write(CREDENTIALS_ENV)

if TOKEN_ENV:
    with open("token.json", "w") as f:
        f.write(TOKEN_ENV)

# optional: make sure .seen.json exists so your code doesn't crash
if not os.path.exists(".seen.json"):
    with open(".seen.json", "w") as f:
        f.write("{}")

# 2. Start your gmail_to_telegram.py in a background thread
def run_bot():
    subprocess.call([sys.executable, "gmail_to_telegram.py"])

# 3. Minimal Flask app so Render Free keeps the service alive
app = Flask(__name__)

@app.route("/")
def health():
    return "Bot and Gmail poller are running."

if __name__ == "__main__":
    t = threading.Thread(target=run_bot)
    t.start()
    # same port we used before
    app.run(host="0.0.0.0", port=10000)
