import html as htmllib  # for HTML entity unescape
import os, json, time, base64, re
from typing import List, Dict
from dotenv import load_dotenv

from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from google.auth.transport.requests import Request

import requests

# ------------ Config ------------
load_dotenv()  # optional; allows .env file
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
GMAIL_QUERY = os.getenv("GMAIL_QUERY")
POLL_SECONDS = int(os.getenv("POLL_SECONDS", "30"))
LABEL_NAME = os.getenv("LABEL_NAME", "TG_POSTED")
MAX_RESULTS = int(os.getenv("MAX_RESULTS", "10"))

# Scopes: readonly + modify for labeling (remove modify if you won't label)
SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]

SEEN_PATH = ".seen.json"      # local cache of sent Gmail message IDs
CRED_FILE = "credentials.json"
TOKEN_FILE = "token.json"
# --------------------------------

def gmail_auth():
    creds = None
    if os.path.exists(TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())  # type: ignore
        else:
            flow = InstalledAppFlow.from_client_secrets_file(CRED_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_FILE, "w") as token:
            token.write(creds.to_json())
    return creds

def ensure_label(service, label_name: str) -> str:
    # Returns labelId; creates if missing
    labels = service.users().labels().list(userId="me").execute().get("labels", [])
    for lb in labels:
        if lb["name"] == label_name:
            return lb["id"]
    body = {"name": label_name, "labelListVisibility": "labelShow", "messageListVisibility": "show"}
    created = service.users().labels().create(userId="me", body=body).execute()
    return created["id"]

def list_messages(service, query: str) -> List[Dict]:
    resp = service.users().messages().list(userId="me", q=query, maxResults=MAX_RESULTS).execute()
    return resp.get("messages", [])

def get_message(service, msg_id: str) -> Dict:
    return service.users().messages().get(userId="me", id=msg_id, format="full").execute()

def parse_headers(payload_headers: List[Dict]) -> Dict[str, str]:
    out = {}
    for h in payload_headers:
        name = h.get("name", "").lower()
        value = h.get("value", "")
        if name in ("from", "to", "subject", "date", "message-id"):
            out[name] = value
    return out

def _decode_part(part):
    data = part.get("body", {}).get("data")
    if not data:
        return None
    return base64.urlsafe_b64decode(data.encode("utf-8")).decode("utf-8", errors="ignore")

def clean_html_to_text(html_text: str) -> str:
    # remove style/script/hidden stuff
    html_text = re.sub(r"(?is)<(script|style|noscript|template)[^>]*>.*?</\1>", "", html_text)
    # line breaks for common tags
    html_text = re.sub(r"(?is)<br\s*/?>", "\n", html_text)
    html_text = re.sub(r"(?is)</(p|div|li|h[1-6])\s*>", "\n", html_text)
    # remove all tags
    html_text = re.sub(r"(?is)<[^>]+>", "", html_text)
    # unescape entities
    html_text = htmllib.unescape(html_text)
    # collapse whitespace
    html_text = re.sub(r"[ \t]+\n", "\n", html_text)
    html_text = re.sub(r"\n{3,}", "\n\n", html_text)
    return html_text.strip()

def extract_body_plain(message: Dict) -> str:
    """Prefer text/plain; else clean text/html; else snippet."""
    payload = message.get("payload", {})
    parts = payload.get("parts")

    # multipart
    if parts:
        # 1) look for text/plain
        for p in parts:
            if p.get("mimeType") == "text/plain":
                txt = _decode_part(p)
                if txt: 
                    return txt.strip()
        # 2) look for text/html
        for p in parts:
            if p.get("mimeType") == "text/html":
                htmltxt = _decode_part(p) or ""
                return clean_html_to_text(htmltxt)

        # 3) nested multiparts
        for p in parts:
            subparts = p.get("parts")
            if subparts:
                for sp in subparts:
                    if sp.get("mimeType") == "text/plain":
                        txt = _decode_part(sp)
                        if txt:
                            return txt.strip()
                    if sp.get("mimeType") == "text/html":
                        htmltxt = _decode_part(sp) or ""
                        return clean_html_to_text(htmltxt)

    # single-part message
    mime = payload.get("mimeType", "")
    bodydata = payload.get("body", {}).get("data")
    if bodydata:
        raw = base64.urlsafe_b64decode(bodydata.encode("utf-8")).decode("utf-8", errors="ignore")
        if mime == "text/html":
            return clean_html_to_text(raw)
        return raw.strip()

    return message.get("snippet", "").strip()

CODE_RE = re.compile(r"\b(\d{4,8})\b")

def pick_single_line(subject: str, body: str) -> str:
    # Split body into logical lines, drop empties, normalize spaces
    lines = [re.sub(r"\s+", " ", ln.strip()) for ln in re.split(r"[\r\n]+", body) if ln.strip()]

    # 1) Prefer the first line that contains a code
    for ln in lines[:20]:
        if CODE_RE.search(ln):
            return ln

    # 2) If subject has a code, use the subject’s first line
    if subject:
        subj_line = re.sub(r"\s+", " ", subject.strip().split("\n", 1)[0])
        if CODE_RE.search(subj_line):
            return subj_line

    # 3) Fallback: first non-empty line or trimmed subject
    if lines:
        return lines[0]
    return (subject or body).strip().split("\n", 1)[0]


def format_for_telegram(headers: Dict[str, str], body: str, max_body_chars=200):
    subj = headers.get("subject", "")
    line = pick_single_line(subj, body)
    if len(line) > max_body_chars:
        line = line[:max_body_chars].rstrip() + " …"
    return line


def send_telegram(text: str):
    if not text or not text.strip():
        return  # nothing to send; skip cleanly
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text.strip(),
        "disable_web_page_preview": True
    }
    r = requests.post(url, data=payload, timeout=20)
    r.raise_for_status()

def load_seen() -> set:
    if os.path.exists(SEEN_PATH):
        try:
            return set(json.load(open(SEEN_PATH)))
        except Exception:
            return set()
    return set()

def save_seen(seen: set):
    with open(SEEN_PATH, "w") as f:
        json.dump(sorted(list(seen)), f)

def add_label_to_message(service, label_id: str, msg_id: str):
    body = {"addLabelIds": [label_id], "removeLabelIds": []}
    service.users().messages().modify(userId="me", id=msg_id, body=body).execute()

def main():
    assert TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID, "Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID"
    creds = gmail_auth()
    service = build("gmail", "v1", credentials=creds)

    label_id = ensure_label(service, LABEL_NAME)
    seen = load_seen()

    print(f"Running with query: {GMAIL_QUERY}")
    while True:
        try:
            msgs = list_messages(service, GMAIL_QUERY)
            print(f"Found {len(msgs)} candidate messages")
            for m in reversed(msgs):  # oldest first
                mid = m["id"]
                if mid in seen:
                    continue
                msg = get_message(service, mid)
                headers = parse_headers(msg.get("payload", {}).get("headers", []))
                body = extract_body_plain(msg)
                text = format_for_telegram(headers, body).strip()
                if not text:
                    # fallback: try subject, else snippet
                    text = headers.get("subject") or msg.get("snippet", "")
                print(f"Posting message {mid[:8]}… -> '{text[:60]}'")
                send_telegram(text)
                seen.add(mid)
                save_seen(seen)
                try:
                    add_label_to_message(service, label_id, mid)
                except Exception as e:
                    print(f"Label add failed: {e}")
            time.sleep(POLL_SECONDS)
        except KeyboardInterrupt:
            print("Exiting...")
            break
        except Exception as e:
            print(f"Error: {e}")
            time.sleep(10)


if __name__ == "__main__":
    main()
