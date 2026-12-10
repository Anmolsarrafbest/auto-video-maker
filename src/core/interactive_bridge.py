"""Unified PC console + ntfy + Telegram interactive relay with single-controller lock."""

import json
from pathlib import Path
from queue import Empty, Queue
import sys
import threading
import time

from filelock import FileLock, Timeout
import requests

from src.core import notify
from src.core.local_secrets import secret
from src.core.paths import STATE_DIR


class InteractiveSession:
    """Coordinate interactive prompts across PC, ntfy, and Telegram with one active controller."""

    def __init__(self, *, mode="auto", timeout_sec=1800, lock_dir=STATE_DIR, input_fn=None):
        if mode not in ("pc", "ntfy", "telegram", "auto"):
            raise ValueError("Interactive mode must be pc, ntfy, telegram, or auto.")
        self.mode = mode
        self.timeout_sec = timeout_sec
        self.lock_dir = Path(lock_dir)
        self.lock_dir.mkdir(parents=True, exist_ok=True)
        self._lock = FileLock(self.lock_dir / "interactive_bridge.lock", timeout=1)
        self._input_fn = input_fn or input
        self.active_channel = None if mode == "auto" else mode
        self._ntfy_since = int(time.time())
        self._ntfy_seen = set()
        self._tg_offset = 0

    def __enter__(self):
        try:
            self._lock.acquire()
        except Timeout as error:
            raise RuntimeError("Another interactive video session is already running.") from error
        self._prime_cursors()
        return self

    def __exit__(self, *_):
        self._lock.release()

    def _ntfy_topics(self):
        topic = secret("NTFY_TOPIC").strip().lstrip("/")
        reply = (secret("NTFY_REPLY_TOPIC").strip() or (f"{topic}-reply" if topic else "")).lstrip("/")
        return topic, reply

    def _telegram_creds(self):
        return secret("TELEGRAM_BOT_TOKEN").strip(), secret("TELEGRAM_CHAT_ID").strip()

    def available_channels(self):
        channels = []
        if self.mode in ("pc", "auto") and (self._input_fn is not input or (sys.stdin and sys.stdin.isatty())):
            channels.append("pc")
        topic, reply = self._ntfy_topics()
        if self.mode in ("ntfy", "auto") and topic and reply:
            channels.append("ntfy")
        token, chat_id = self._telegram_creds()
        if self.mode in ("telegram", "auto") and token and chat_id:
            channels.append("telegram")
        if self.mode != "auto" and self.mode not in channels:
            channels = [self.mode]
        return channels

    def _prime_cursors(self):
        token, _ = self._telegram_creds()
        if token:
            try:
                resp = requests.get(f"https://api.telegram.org/bot{token}/getUpdates",
                                    params={"timeout": 0}, timeout=8)
                if resp.ok:
                    updates = resp.json().get("result", ())
                    if updates:
                        self._tg_offset = updates[-1]["update_id"] + 1
            except (requests.RequestException, ValueError, KeyError):
                pass
        self._ntfy_since = int(time.time())

    def send_alert(self, title, body, *, priority="3"):
        """Send a one-way status notification to all configured notification targets."""
        print(f"[{title}] {body}", flush=True)
        payload = {"title": title, "body": body, "priority": priority, "tags": "movie_camera", "actions": ""}
        return notify.send_notifications(f"{title}\n{body}", ntfy_payload=payload)

    def send_video_preview(self, video_path, caption):
        """Send a preview video to Telegram (if configured) and path/summary via ntfy/PC."""
        path = Path(video_path)
        print(f"\n[PREVIEW READY] {path}\n{caption}", flush=True)
        token, chat_id = self._telegram_creds()
        if token and chat_id and path.is_file():
            try:
                with path.open("rb") as handle:
                    requests.post(
                        f"https://api.telegram.org/bot{token}/sendVideo",
                        data={"chat_id": chat_id, "caption": caption[:1024]},
                        files={"video": (path.name, handle, "video/mp4")},
                        timeout=60,
                    )
            except requests.RequestException as error:
                print(f"Telegram preview upload failed ({type(error).__name__}).", file=sys.stderr)
        ntfy_topic, _ = self._ntfy_topics()
        if ntfy_topic:
            try:
                notify.send_ntfy(ntfy_topic, f"{caption}\nPreview file: {path}", title="10s Video Preview Ready",
                                 priority="4")
            except requests.RequestException as error:
                print(f"ntfy preview alert failed ({type(error).__name__}).", file=sys.stderr)

    def _dispatch_ntfy(self, title, prompt, options):
        topic, reply = self._ntfy_topics()
        if not topic or not reply:
            raise ValueError("NTFY_TOPIC and NTFY_REPLY_TOPIC must be set for ntfy mode.")
        actions = ""
        if options and len(options) <= 3:
            actions = "; ".join(
                f"http, {label}, https://ntfy.sh/{reply}, body={value}"
                for value, label in options
            )
        body = f"{prompt}\n\nReply on topic '{reply}' (e.g. 1-5, duration, or 'approve')."
        notify.send_ntfy(topic, body[:3800], title=title, priority="4", actions=actions)

    def _dispatch_telegram(self, title, prompt, options):
        token, chat_id = self._telegram_creds()
        if not token or not chat_id:
            raise ValueError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set for telegram mode.")
        payload = {"chat_id": chat_id, "text": f"{title}\n\n{prompt}"[:4000]}
        if options:
            payload["reply_markup"] = {
                "inline_keyboard": [[{"text": label[:48], "callback_data": str(value)[:64]}] for value, label in options]
            }
        requests.post(f"https://api.telegram.org/bot{token}/sendMessage", json=payload, timeout=15)

    def _poll_ntfy(self, stop_event):
        _, reply = self._ntfy_topics()
        while not stop_event.is_set():
            try:
                resp = requests.get(
                    f"https://ntfy.sh/{reply}/json",
                    params={"poll": "1", "since": str(self._ntfy_since)},
                    timeout=15,
                )
                if resp.ok:
                    for line in resp.text.splitlines():
                        line = line.strip()
                        if not line:
                            continue
                        event = json.loads(line)
                        eid = event.get("id")
                        if event.get("event") != "message" or not eid or eid in self._ntfy_seen:
                            continue
                        self._ntfy_seen.add(eid)
                        self._ntfy_since = max(self._ntfy_since, int(event.get("time", self._ntfy_since)) + 1)
                        text = str(event.get("message", "")).strip()
                        if text:
                            return text
            except (requests.RequestException, ValueError):
                pass
            stop_event.wait(2.5)
        return None

    def _poll_telegram(self, stop_event):
        token, chat_id = self._telegram_creds()
        while not stop_event.is_set():
            try:
                resp = requests.get(
                    f"https://api.telegram.org/bot{token}/getUpdates",
                    params={"offset": self._tg_offset, "timeout": 10},
                    timeout=15,
                )
                if resp.ok:
                    for update in resp.json().get("result", ()):
                        self._tg_offset = max(self._tg_offset, update["update_id"] + 1)
                        if cb := update.get("callback_query"):
                            if str(cb.get("message", {}).get("chat", {}).get("id")) == str(chat_id):
                                try:
                                    requests.post(f"https://api.telegram.org/bot{token}/answerCallbackQuery",
                                                  json={"callback_query_id": cb["id"]}, timeout=5)
                                except requests.RequestException:
                                    pass
                                data = str(cb.get("data", "")).strip()
                                if data:
                                    return data
                        if msg := update.get("message"):
                            if str(msg.get("chat", {}).get("id")) == str(chat_id):
                                text = str(msg.get("text", "")).strip()
                                if text:
                                    return text
            except (requests.RequestException, ValueError, KeyError):
                pass
            stop_event.wait(1.0)
        return None

    def ask(self, title, prompt, *, options=None):
        """Send a prompt to the active channel (or race available channels in auto mode) and return reply."""
        channels = [self.active_channel] if self.active_channel else self.available_channels()
        if not channels:
            raise RuntimeError("No interactive input channel available (set NTFY_TOPIC, Telegram, or run in a terminal).")
        if "pc" in channels:
            print(f"\n=== {title} ===\n{prompt}", flush=True)
            if options:
                for value, label in options:
                    print(f"  [{value}] {label}", flush=True)
        if "ntfy" in channels:
            self._dispatch_ntfy(title, prompt, options)
        if "telegram" in channels:
            self._dispatch_telegram(title, prompt, options)

        if channels == ["pc"]:
            reply = str(self._input_fn("\nYour reply: ")).strip()
            self.active_channel = "pc"
            return reply

        stop_event = threading.Event()
        answers = Queue()

        def run_channel(name):
            try:
                if name == "pc":
                    val = str(self._input_fn("\nYour reply (or reply from phone): ")).strip()
                elif name == "ntfy":
                    val = self._poll_ntfy(stop_event)
                else:
                    val = self._poll_telegram(stop_event)
                if val and not stop_event.is_set():
                    answers.put((name, val))
            except EOFError:
                pass

        for ch in channels:
            threading.Thread(target=run_channel, args=(ch,), daemon=True).start()

        try:
            winner, reply = answers.get(timeout=self.timeout_sec)
        except Empty as error:
            stop_event.set()
            raise TimeoutError(f"Timed out waiting {self.timeout_sec}s for interactive reply.") from error
        stop_event.set()
        if self.active_channel is None:
            self.active_channel = winner
            print(f"[Interactive Bridge] Locked session control to '{winner}'.", flush=True)
        return reply


def main():
    import argparse

    parser = argparse.ArgumentParser(description="CLI bridge for Antigravity automation <-> PC/ntfy/Telegram.")
    sub = parser.add_subparsers(dest="command", required=True)
    alert = sub.add_parser("alert")
    alert.add_argument("--title", required=True)
    alert.add_argument("--message", required=True)
    alert.add_argument("--priority", default="3")
    ask_cmd = sub.add_parser("ask")
    ask_cmd.add_argument("--mode", choices=("pc", "ntfy", "telegram", "auto"), default="auto")
    ask_cmd.add_argument("--title", required=True)
    ask_cmd.add_argument("--message", default="")
    ask_cmd.add_argument("--message-file", type=Path, default=None)
    ask_cmd.add_argument("--option", action="append", default=[], help="value:label option")
    preview = sub.add_parser("preview")
    preview.add_argument("--video", type=Path, required=True)
    preview.add_argument("--caption", required=True)
    args = parser.parse_args()

    if args.command == "alert":
        with InteractiveSession(mode="pc") as session:
            session.send_alert(args.title, args.message, priority=args.priority)
        return
    if args.command == "preview":
        with InteractiveSession(mode="pc") as session:
            session.send_video_preview(args.video, args.caption)
        return
    prompt = args.message_file.read_text(encoding="utf-8") if args.message_file else args.message
    opts = [tuple(item.split(":", 1)) if ":" in item else (item, item) for item in args.option] or None
    with InteractiveSession(mode=args.mode) as session:
        print(session.ask(args.title, prompt, options=opts))


if __name__ == "__main__":
    main()
