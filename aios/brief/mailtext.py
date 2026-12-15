"""메일 본문을 글자로 (F39): Gmail·IMAP 공용.

- HTML은 글자로만 바꾼다(스크립트·스타일·이미지 버림) → 상세 화면에서 원격 이미지가 안 불려 보낸 쪽에 '읽음'이 안 간다.
- 링크는 '글자 (주소)' 꼴로 남긴다. 화면에서 누를 수 있게 할지는 화면이 정한다(스팸·의심은 가림).
- 외국어 판단은 한글 비율로(로컬, 모델 안 씀).
"""
from __future__ import annotations

import base64
import re
import sqlite3
from html.parser import HTMLParser

BODY_MAX = 100_000  # 이보다 긴 본문은 잘라 저장(truncated=1)

HTML_MAX = 2_000_000  # 이보다 긴 HTML은 앞부분만 글자로 바꾼다

_SKIP = {"script", "style", "head", "title", "noscript", "svg", "template"}
_BREAKS = {"br", "p", "div", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "blockquote", "hr", "section", "article"}


class _Text(HTMLParser):
    """HTML → 글자. 표준 라이브러리 파서라 입력 길이에 비례한 시간만 든다(정규식 되짚기 없음 — 악성 HTML로 수집이 멈추지 않게)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0
        self.link: tuple[str, list[str]] | None = None

    def _put(self, s: str):
        (self.link[1] if self.link else self.out).append(s)

    def _block(self):
        """블록 경계: 이미 줄이 바뀌었으면 또 바꾸지 않는다 (<p>…</p><p> 가 빈 줄 두 개가 되지 않게)."""
        buf = self.link[1] if self.link else self.out
        for piece in reversed(buf):
            if piece.strip(" \t"):
                if not piece.rstrip(" \t").endswith("\n"):
                    buf.append("\n")
                return

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP:
            self.skip += 1
        elif self.skip:
            return
        elif tag == "a":
            self._close_link()
            self.link = (dict(attrs).get("href") or "", [])
        elif tag == "li":
            self._block()
            self._put("• ")
        elif tag == "br":
            self._put("\n")
        elif tag in _BREAKS:
            self._block()

    def handle_startendtag(self, tag, attrs):
        if not self.skip and tag in ("br", "hr"):
            self._put("\n")

    def handle_endtag(self, tag):
        if tag in _SKIP:
            self.skip = max(0, self.skip - 1)
        elif self.skip:
            return
        elif tag == "a":
            self._close_link()
        elif tag in ("td", "th"):
            self._put("  ")
        elif tag in _BREAKS or tag == "li":
            self._block()

    def handle_data(self, data):
        if not self.skip:
            self._put(data)

    def _close_link(self):
        if self.link:
            href, parts = self.link
            self.link = None
            self.out.append(_link_text(href.strip(), "".join(parts).strip()))

    def text(self) -> str:
        self._close_link()
        return "".join(self.out)


def _link_text(href: str, text: str) -> str:
    low = href.lower()
    if low.startswith(("mailto:", "tel:")):
        return text or href.split(":", 1)[1]
    if not low.startswith(("http://", "https://")):
        return text
    if not text or text == href:
        return href
    return f"{text} ({href})"


def html_to_text(src: str) -> str:
    p = _Text()
    try:
        p.feed((src or "")[:HTML_MAX])
        p.close()
    except Exception:  # noqa: BLE001 - 깨진 HTML은 모은 데까지
        pass
    return tidy(p.text())


def tidy(text: str) -> str:
    lines = [re.sub(r"[ \t ​‌‍﻿]+", " ", ln).strip() for ln in (text or "").replace("\r", "").split("\n")]
    out, blank = [], 0
    for ln in lines:
        blank = blank + 1 if not ln else 0
        if blank <= 1:
            out.append(ln)
    return "\n".join(out).strip()


def from_email_message(msg) -> str:
    """email.message.EmailMessage(policy=default) → 본문 글자. text/plain 먼저, 없으면 HTML."""
    try:
        part = msg.get_body(preferencelist=("plain", "html"))
        if part is None:
            return ""
        text = part.get_content()
        return html_to_text(text) if part.get_content_subtype() == "html" else tidy(text)
    except Exception:  # noqa: BLE001 - 깨진 인코딩
        return ""


def _b64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _charset(part: dict) -> str:
    for h in part.get("headers", []):
        if h.get("name", "").lower() == "content-type":
            m = re.search(r'charset="?([\w.-]+)', h.get("value", ""), re.I)
            if m:
                return m.group(1)
    return "utf-8"


def from_gmail_payload(payload: dict) -> str:
    """Gmail API format=full 의 payload → 본문 글자. 첨부(attachmentId)는 건너뛴다."""
    found: dict[str, str] = {}

    def walk(p: dict):
        mime = (p.get("mimeType") or "").lower()
        data = (p.get("body") or {}).get("data")
        if data and mime in ("text/plain", "text/html") and mime not in found and not p.get("filename"):
            raw = _b64(data)
            cs = _charset(p)
            try:
                found[mime] = raw.decode(cs, "replace")
            except LookupError:
                found[mime] = raw.decode("utf-8", "replace")
        for c in p.get("parts") or []:
            walk(c)

    try:
        walk(payload or {})
    except Exception:  # noqa: BLE001 - 깨진 base64 등
        return ""
    if "text/plain" in found and found["text/plain"].strip():
        return tidy(found["text/plain"])
    if "text/html" in found:
        return html_to_text(found["text/html"])
    return ""


_HANGUL = re.compile(r"[가-힣ㄱ-ㆎ]")
_LETTER = re.compile(r"[^\W\d_]")


def is_foreign(*texts: str) -> bool:
    """한국어가 아닌 메일인지. 글자 중 한글이 20% 미만이면 외국어(글자가 너무 적으면 한국어로 봄)."""
    s = " ".join(t for t in texts if t)
    s = re.sub(r"https?://\S+|[\w.+-]+@[\w.-]+", " ", s)  # 주소·링크는 빼고 센다
    letters = len(_LETTER.findall(s))
    if letters < 12:
        return False
    return len(_HANGUL.findall(s)) / letters < 0.2


def save_body(conn: sqlite3.Connection, account: str, mail_id: str, text: str) -> None:
    """본문 저장. 이미 있으면 그대로(같은 메일을 다시 수집하면 예전 메일의 빈 본문만 채워진다)."""
    if not text:
        return
    cut = len(text) > BODY_MAX
    with conn:
        conn.execute("INSERT OR IGNORE INTO email_bodies(account, id, body, truncated) VALUES (?, ?, ?, ?)",
                     (account, mail_id, text[:BODY_MAX], int(cut)))
