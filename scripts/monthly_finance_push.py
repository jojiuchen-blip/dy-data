"""One monthly finance file per group. No link, token or response text in logs."""
from __future__ import annotations

from datetime import datetime, timedelta
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo

SH = ZoneInfo("Asia/Shanghai")
LIMIT = 20 * 1024 * 1024
HOST = "qyapi.weixin.qq.com"
WORKER = "dy-dashboard-worker-1"


def period(now):
    local = now.astimezone(SH)
    if local < datetime(2027, 1, 1, 0, 5, tzinfo=SH):
        return None
    return (local.date().replace(day=1) - timedelta(days=1)).strftime("%Y-%m")


def read_certified(month):
    result = subprocess.run(
        ["/usr/bin/docker", "exec", "-i", WORKER, "python", "-", month],
        input=Path(__file__).with_name("finance_delivery.py").read_bytes(),
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=145, check=True,
    )
    if result.stdout == b"DY152 WAIT\n":
        return None
    header, _, data = result.stdout.partition(b"\n")
    match = re.fullmatch(rb"DY152 ([0-9a-f]{64}) ([0-9a-f]{64})", header)
    if (not match or sha256(data).hexdigest().encode() != match[2]
            or not data.startswith(b"PK\x03\x04") or len(data) > LIMIT):
        raise ValueError("invalid report stream")
    return match[1].decode(), data


class Bot:
    def __init__(self, address):
        found = re.fullmatch(r"https://qyapi\.weixin\.qq\.com/cgi-bin/webhook/send\?key="
                             r"([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})", address)
        if not found:
            raise ValueError("unapproved endpoint")
        self._key = found[1]
        self.target = sha256(address.encode()).hexdigest()

    def _post(self, action, content_type, body):
        url = "/cgi-bin/webhook/" + action + "?key=" + self._key
        if action == "upload_media":
            url += "&type=file"
        conn = http.client.HTTPSConnection(HOST, timeout=25)
        try:
            conn.request("POST", url, body, {"Content-Type": content_type})
            response = conn.getresponse()
            if response.status != 200:
                raise ValueError("no receipt")
            receipt = json.loads(response.read(65536))
            if type(receipt.get("errcode")) is not int:
                raise ValueError("no result code")
            return receipt
        finally:
            conn.close()

    def upload(self, name, data):
        if not 0 < len(data) <= LIMIT or not re.fullmatch(r"[\w.-]+\.xlsx", name):
            raise ValueError("attachment")
        boundary = secrets.token_hex(20)
        prefix = (f'--{boundary}\r\nContent-Disposition: form-data; name="media"; '
                  f'filename="{name}"; filelength={len(data)}\r\n'
                  'Content-Type: application/vnd.openxmlformats-officedocument.spreadsheetml.sheet\r\n\r\n')
        body = prefix.encode() + data + f"\r\n--{boundary}--\r\n".encode()
        result = self._post("upload_media", "multipart/form-data; boundary=" + boundary, body)
        if result["errcode"] or not result.get("media_id"):
            raise ValueError("upload rejected")
        return result["media_id"]

    def send(self, media_id):
        body = json.dumps({"msgtype": "file", "file": {"media_id": media_id}}).encode()
        return self._post("send", "application/json", body)["errcode"]


def atomic(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
        if os.name == "posix":
            directory = os.open(path.parent, os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        tmp.unlink(missing_ok=True)


def deliver(root, month, target, get, sender):
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[012])", month) or month < "2026-12":
        raise ValueError("month")
    folder = root / month
    folder.mkdir(exist_ok=True, mode=0o700)
    receipt = folder / "receipt.json"
    record = json.loads(receipt.read_bytes()) if receipt.exists() else {}
    if record:
        if record["target"] != target:
            return "recipient_changed"
        if record["month"] != month:
            raise ValueError("receipt scope")
        if record["state"] == "sent":
            return "sent"
        if record["state"] not in {"retry", "verified"}:
            return "uncertain"

    candidate = get()
    if not candidate:
        return "waiting"
    version, data = candidate
    if not re.fullmatch("[0-9a-f]{64}", version) or not data.startswith(b"PK\x03\x04") or len(data) > LIMIT:
        raise ValueError("bad attachment")
    name = f"抖音分佣月结明细-{month}-{version[:12]}.xlsx"
    path = folder / name
    if record and version == record["version"]:
        # Retry the original verified bytes, including the workbook creation time.
        data = path.read_bytes()
        if sha256(data).hexdigest() != record["file_sha256"]:
            raise ValueError("archive changed")
    else:
        atomic(path, data)
        record = dict(month=month, target=target, version=version, file_sha256=sha256(data).hexdigest(),
                      attempts=0, verified_at=datetime.now(SH).isoformat())

    def mark(state, code=None):
        record.update(state=state, result=code, updated_at=datetime.now(SH).isoformat())
        atomic(receipt, json.dumps(record, sort_keys=True).encode())
        return state

    record["attempts"] += 1
    mark("verified")
    try:
        media = sender.upload(name, data)
    except Exception:
        return mark("retry")
    # A process killed during POST leaves this barrier for manual investigation.
    mark("sending")
    try:
        code = sender.send(media)
    except Exception:
        return mark("uncertain")
    return mark("sent" if code == 0 else "retry", code)


def main():
    import fcntl

    root = Path(os.environ["STATE_DIRECTORY"])
    with (root / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        bot = Bot((Path(os.environ["CREDENTIALS_DIRECTORY"]) / "wecom").read_text().strip())
        month = period(datetime.now(SH))
        if not month:
            print("waiting_period")
            return 0
        state = deliver(root, month, bot.target, lambda: read_certified(month), bot)
        print(month, state)
        return 0 if state in {"waiting", "sent"} else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print("monthly delivery failed", type(exc).__name__, file=sys.stderr)
        sys.exit(1)
