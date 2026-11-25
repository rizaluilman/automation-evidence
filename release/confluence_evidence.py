"""Upload local test evidence and render it into Confluence table rows."""

from __future__ import annotations

import argparse
import html
import http.client
import io
import json
import mimetypes
import os
import posixpath
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable


SCREEN_FOLDERS = {"screen capture", "screen capture android", "screen capture ios"}
ROW_10_FOLDERS = {"database", "kafka", "log"}
ROW_FOLDERS = {9: SCREEN_FOLDERS, 10: ROW_10_FOLDERS}
ROOT_FILE_HINTS = {"database": "Database", "db": "Database", "kafka": "Kafka", "log": "Log"}
INLINE_TEXT_CATEGORIES = {"log", "kafka"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
CANONICAL_CATEGORIES = {
    "screen capture": "Screen Capture",
    "screen capture android": "Screen Capture Android",
    "screen capture ios": "Screen Capture iOS",
    "database": "Database",
    "kafka": "Kafka",
    "log": "Log",
}


def category_target_row(category: str) -> int:
    """Return target table row (9 or 10) for a given evidence category.

    Row 10 is reserved for Database, Kafka, and Log.
    All other categories (Screen Capture, Screen Capture Android/iOS, CORE, PIS, NDS,
    or any other custom folder name) go to Row 9.
    """
    if category.strip().casefold() in ROW_10_FOLDERS:
        return 10
    return 9


@dataclass(frozen=True)
class EvidenceFile:
    category: str
    path: Path
    inline_text: bool = False
    tc_name: str = ""

    @property
    def attachment_name(self) -> str:
        if self.tc_name:
            return f"{self.tc_name}_{self.category}_{self.path.name}"
        return self.path.name


@dataclass(frozen=True)
class Page:
    page_id: str
    title: str
    version: int
    storage: str


class ConfluenceError(RuntimeError):
    """Raised when a Confluence request fails."""


class ConfluenceClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        username: str | None = None,
        timeout: int = 120,
        max_retries: int = 3,
        retry_delay: float = 2.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.username = username or os.getenv("CONFLUENCE_USERNAME")
        self.timeout = timeout
        self.max_retries = max_retries
        self.retry_delay = retry_delay

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        content_type: str = "application/json",
        headers: dict[str, str] | None = None,
    ) -> tuple[int, bytes]:
        url = self.base_url + path
        request_headers = {
            "Accept": "application/json",
            "Content-Type": content_type,
            "Connection": "close",
            **(headers or {}),
        }
        if self.username or ":" in self.token:
            import base64

            credentials = self.token if ":" in self.token else f"{self.username}:{self.token}"
            request_headers["Authorization"] = "Basic " + base64.b64encode(credentials.encode()).decode()
        else:
            request_headers["Authorization"] = "Bearer " + self.token

        attempts = 0
        current_delay = self.retry_delay
        while True:
            attempts += 1
            request = urllib.request.Request(
                url,
                data=body,
                method=method,
                headers=request_headers,
            )
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    return response.status, response.read()
            except urllib.error.HTTPError as error:
                detail = error.read().decode("utf-8", errors="replace")
                # Do not retry on 4xx client errors (e.g. 400 Bad Request, 401 Unauthorized, 404 Not Found, 409 Conflict)
                if error.code < 500 or attempts > self.max_retries:
                    raise ConfluenceError(f"{method} {path} failed ({error.code}): {detail[:500]}") from error
                print(f"  [!] HTTP {error.code} saat {method} {path}. Mencoba ulang ({attempts}/{self.max_retries}) dalam {current_delay:.1f}s...")
                time.sleep(current_delay)
                current_delay *= 2
            except (
                urllib.error.URLError,
                http.client.HTTPException,
                ConnectionError,
                TimeoutError,
                socket.timeout,
                OSError,
            ) as error:
                reason = getattr(error, "reason", error)
                if attempts > self.max_retries:
                    raise ConfluenceError(f"{method} {path} failed: {reason}") from error
                print(f"  [!] Koneksi terputus ({reason}). Mencoba ulang ({attempts}/{self.max_retries}) dalam {current_delay:.1f}s...")
                time.sleep(current_delay)
                current_delay *= 2

    def get_page(self, page_id: str) -> Page:
        query = urllib.parse.urlencode({"expand": "body.storage,version"})
        _, payload = self._request("GET", f"/rest/api/content/{page_id}?{query}")
        data = json.loads(payload)
        return Page(
            page_id=str(data["id"]),
            title=data["title"],
            version=int(data["version"]["number"]),
            storage=data["body"]["storage"]["value"],
        )

    def upload_attachment(self, page_id: str, evidence: EvidenceFile) -> bool:
        filename = evidence.attachment_name
        endpoint = f"/rest/api/content/{page_id}/child/attachment"
        content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        boundary = b"----ConfluenceEvidenceUploader"
        data = evidence.path.read_bytes()
        multipart = (
            b"--" + boundary + b"\r\n"
            + f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'.encode()
            + f"Content-Type: {content_type}\r\n\r\n".encode()
            + data
            + b"\r\n--" + boundary + b"--\r\n"
        )
        try:
            self._request(
                "POST",
                endpoint,
                body=multipart,
                content_type=f"multipart/form-data; boundary={boundary.decode()}",
                headers={"X-Atlassian-Token": "no-check"},
            )
            return True
        except ConfluenceError as error:
            error_text = str(error)
            if "409" not in error_text and "same file name as an existing attachment" not in error_text:
                raise
            query = urllib.parse.urlencode({"filename": filename, "expand": "results.id,results.extensions"})
            _, payload = self._request("GET", f"/rest/api/content/{page_id}/child/attachment?{query}")
            attachments = json.loads(payload).get("results", [])
            if not attachments:
                raise ConfluenceError(f"Attachment {filename!r} already exists but could not be located") from error
            existing_size = attachments[0].get("extensions", {}).get("fileSize")
            if existing_size is not None and int(existing_size) == len(data):
                return False
            self._request(
                "POST",
                f"/rest/api/content/{page_id}/child/attachment/{attachments[0]['id']}/data",
                body=multipart,
                content_type=f"multipart/form-data; boundary={boundary.decode()}",
                headers={"X-Atlassian-Token": "no-check"},
            )
            return True

    def update_page(self, page: Page, storage: str) -> None:
        payload = json.dumps(
            {
                "version": {"number": page.version + 1},
                "title": page.title,
                "type": "page",
                "body": {"storage": {"value": storage, "representation": "storage"}},
            }
        ).encode()
        self._request("PUT", f"/rest/api/content/{page.page_id}", body=payload)


def parse_selection(selection: str, available: Iterable[str]) -> list[str]:
    """Expand values such as ``TC001,TC003-TC005,all`` in numeric order."""
    if not selection or not selection.strip():
        raise ValueError("Tidak ada TC yang dipilih. Gunakan --select (contoh: --select TC001)")
    names = {name.upper() for name in available}
    if selection.strip().lower() == "all":
        if not names:
            raise ValueError("Tidak ada folder TC yang tersedia untuk dipilih")
        return sorted(names, key=tc_sort_key)
    selected: set[str] = set()
    for item in selection.split(","):
        value = item.strip().upper()
        if not value:
            continue
        match = re.fullmatch(r"TC(\d+)-TC(\d+)", value)
        if match:
            start, end = map(int, match.groups())
            if start > end:
                raise ValueError(f"Invalid TC range: {item}")
            selected.update(f"TC{number:03d}" for number in range(start, end + 1))
        elif re.fullmatch(r"TC\d+", value):
            selected.add(value)
        else:
            raise ValueError(f"Invalid test case selector: {item}")
    if not selected:
        raise ValueError("Tidak ada TC yang dipilih. Gunakan --select (contoh: --select TC001)")
    unknown = selected - names
    if unknown:
        raise ValueError(f"Test case folder(s) not found: {', '.join(sorted(unknown))}")
    return sorted(selected, key=tc_sort_key)


def tc_sort_key(name: str) -> tuple[int, str]:
    match = re.search(r"(\d+)$", name)
    return (int(match.group(1)) if match else sys.maxsize, name)


def natural_sort_key(value: str) -> tuple[object, ...]:
    return tuple(int(part) if part.isdigit() else part.casefold() for part in re.split(r"(\d+)", value))


def _canonical_category(name: str) -> str:
    return CANONICAL_CATEGORIES.get(name.strip().casefold(), name.strip())


def _is_inline_text_file(category: str, path: Path) -> bool:
    """Return True if the file should be rendered as inline text rather than uploaded as an attachment.

    Any .txt file (e.g. test.txt, log.txt, kafka.txt) is rendered as inline text.
    Image files (.png, .jpg, etc.) are always uploaded as attachments.
    """
    if path.suffix.casefold() == ".txt":
        return True
    if category.casefold() in INLINE_TEXT_CATEGORIES and path.suffix.casefold() not in IMAGE_SUFFIXES:
        return True
    return path.name.casefold() in {"log.txt", "kafka.txt"}


def collect_evidence(tc_dir: Path, tc_name: str = "") -> list[EvidenceFile]:
    evidence: list[EvidenceFile] = []
    for child in sorted(tc_dir.iterdir(), key=lambda path: natural_sort_key(path.name)):
        if child.is_dir():
            if not child.name.strip():
                continue
            files = sorted((path for path in child.rglob("*") if path.is_file()), key=lambda path: natural_sort_key(str(path.relative_to(child))))
            if not files:
                continue
            category = _canonical_category(child.name)
            evidence.extend(
                EvidenceFile(category, path, inline_text=_is_inline_text_file(category, path), tc_name=tc_name)
                for path in files
            )
        elif child.is_file():
            stem = child.stem.casefold()
            category = next((value for hint, value in ROOT_FILE_HINTS.items() if hint in stem), None)
            if category:
                evidence.append(
                    EvidenceFile(category, child, inline_text=_is_inline_text_file(category, child), tc_name=tc_name)
                )
    return evidence


IMAGE_LARGE_HEIGHT = 400


def _attachment_markup(page_id: str, item: EvidenceFile) -> str:
    attachment_name = html.escape(item.attachment_name, quote=True)
    display_name = html.escape(item.path.name, quote=True)
    href = f"/download/attachments/{urllib.parse.quote(page_id)}/{urllib.parse.quote(item.attachment_name)}"
    if item.path.suffix.casefold() in IMAGE_SUFFIXES:
        return (
            f'<ac:image ac:height="{IMAGE_LARGE_HEIGHT}">'
            f'<ri:attachment ri:filename="{attachment_name}" /></ac:image>'
        )
    return f'<p><a href="{html.escape(href, quote=True)}">{display_name}</a></p>'


def _evidence_markup(page_id: str, item: EvidenceFile) -> str:
    if item.inline_text:
        content = html.escape(item.path.read_text(encoding="utf-8", errors="replace").strip("\r\n"))
        content = content.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br />")
        return f"<p>{content}</p>"
    return _attachment_markup(page_id, item)


def _render_items_body(page_id: str, files: list[EvidenceFile]) -> str:
    parts: list[str] = []
    current_images: list[str] = []

    def flush_images() -> None:
        if current_images:
            parts.append(f"<p>{' '.join(current_images)}</p>")
            current_images.clear()

    for item in files:
        if item.path.suffix.casefold() in IMAGE_SUFFIXES and not item.inline_text:
            current_images.append(_evidence_markup(page_id, item))
        else:
            flush_images()
            parts.append(_evidence_markup(page_id, item))
    flush_images()
    return "".join(parts)


def render_tc_evidence(tc_name: str, root: Path, page_id: str, *, prefix_attachment: bool = True) -> dict[int, str]:
    result: dict[int, dict[str, list[EvidenceFile]]] = {9: {}, 10: {}}
    evidence = collect_evidence(root / tc_name, tc_name=tc_name if prefix_attachment else "")
    for item in evidence:
        row = category_target_row(item.category)
        result[row].setdefault(item.category, []).append(item)
    rendered: dict[int, str] = {}
    for row, groups in result.items():
        rendered[row] = "".join(
            f'<ac:structured-macro ac:name="expand"><ac:parameter ac:name="title">{html.escape(category)}</ac:parameter>'
            f'<ac:rich-text-body>{_render_items_body(page_id, sorted(files, key=lambda ef: natural_sort_key(str(ef.path))))}</ac:rich-text-body></ac:structured-macro>'
            for category, files in sorted(groups.items(), key=lambda pair: natural_sort_key(pair[0]))
        )
    return rendered


def render_evidence(tc_names: list[str], root: Path, page_id: str) -> dict[int, str]:
    result: dict[int, dict[str, list[tuple[str, EvidenceFile]]]] = {9: {}, 10: {}}
    for tc_name in tc_names:
        evidence = collect_evidence(root / tc_name)
        for item in evidence:
            row = category_target_row(item.category)
            result[row].setdefault(item.category, []).append((tc_name, item))
    rendered: dict[int, str] = {}
    for row, groups in result.items():
        rendered[row] = "".join(
            f'<ac:structured-macro ac:name="expand"><ac:parameter ac:name="title">{html.escape(category)}</ac:parameter>'
            f'<ac:rich-text-body>{_render_items_body(page_id, [item for _, item in sorted(files, key=lambda pair: (tc_sort_key(pair[0]), natural_sort_key(str(pair[1].path))))])}</ac:rich-text-body></ac:structured-macro>'
            for category, files in sorted(groups.items(), key=lambda pair: natural_sort_key(pair[0]))
        )
    return rendered


EXPAND_RE = re.compile(
    r"<ac:structured-macro\b[^>]*\bac:name=[\"']expand[\"'][^>]*>.*?</ac:structured-macro>",
    flags=re.IGNORECASE | re.DOTALL,
)


def find_expand_macros(text: str) -> list[str]:
    """Return all top-level <ac:structured-macro ac:name="expand">...</ac:structured-macro> markups,
    properly handling nested <ac:structured-macro> tags without premature truncation.
    """
    matches: list[str] = []
    tag_re = re.compile(
        r"(<ac:structured-macro\b[^>]*>)|(</ac:structured-macro\s*>)",
        flags=re.IGNORECASE,
    )
    pos = 0
    text_len = len(text)
    while pos < text_len:
        expand_open = re.search(
            r"<ac:structured-macro\b[^>]*\bac:name=[\"']expand[\"'][^>]*>",
            text[pos:],
            flags=re.IGNORECASE,
        )
        if not expand_open:
            break
        start_idx = pos + expand_open.start()
        curr_idx = pos + expand_open.end()
        depth = 1
        found_end = False
        for m in tag_re.finditer(text, curr_idx):
            if m.group(1):
                depth += 1
            else:
                depth -= 1
                if depth == 0:
                    end_idx = m.end()
                    matches.append(text[start_idx:end_idx])
                    pos = end_idx
                    found_end = True
                    break
        if not found_end:
            break
    return matches


def sub_expand_macros(replacer, text: str) -> str:
    """Replace all top-level expand macros using a replacer function,
    properly handling nested <ac:structured-macro> tags.
    """
    tag_re = re.compile(
        r"(<ac:structured-macro\b[^>]*>)|(</ac:structured-macro\s*>)",
        flags=re.IGNORECASE,
    )
    parts: list[str] = []
    last_idx = 0
    pos = 0
    text_len = len(text)
    while pos < text_len:
        expand_open = re.search(
            r"<ac:structured-macro\b[^>]*\bac:name=[\"']expand[\"'][^>]*>",
            text[pos:],
            flags=re.IGNORECASE,
        )
        if not expand_open:
            break
        start_idx = pos + expand_open.start()
        curr_idx = pos + expand_open.end()
        depth = 1
        found_end = False
        for m in tag_re.finditer(text, curr_idx):
            if m.group(1):
                depth += 1
            else:
                depth -= 1
                if depth == 0:
                    end_idx = m.end()
                    parts.append(text[last_idx:start_idx])
                    macro_markup = text[start_idx:end_idx]
                    replacement = replacer(macro_markup)
                    parts.append(replacement)
                    last_idx = end_idx
                    pos = end_idx
                    found_end = True
                    break
        if not found_end:
            break
    parts.append(text[last_idx:])
    return "".join(parts)
EXPAND_TITLE_RE = re.compile(
    r"<ac:parameter\b[^>]*\bac:name=[\"']title[\"'][^>]*>(.*?)</ac:parameter>",
    flags=re.IGNORECASE | re.DOTALL,
)
RICH_TEXT_BODY_RE = re.compile(
    r"<ac:rich-text-body\b[^>]*>(.*?)</ac:rich-text-body>",
    flags=re.IGNORECASE | re.DOTALL,
)
ANY_TC_CELL_RE = re.compile(r"^\s*TC[\s_-]*0*\d+\s*$", flags=re.IGNORECASE)
ATTACHMENT_FILENAME_RE = re.compile(r'\bri:filename=["\']([^"\']+)["\']', flags=re.IGNORECASE)
HREF_ATTACHMENT_RE = re.compile(r'/download/attachments/[^/]+/([^"\'?<>]+)', flags=re.IGNORECASE)
IMAGE_TAG_RE = re.compile(r"<ac:image\b([^>]*)>", flags=re.IGNORECASE)
IMAGE_HEIGHT_RE = re.compile(r'\bac:height=["\'](\d+)["\']', flags=re.IGNORECASE)


def _expand_title(markup: str) -> str | None:
    match = EXPAND_TITLE_RE.search(markup)
    return html.unescape(re.sub(r"<[^>]+>", "", match.group(1))).strip() if match else None


def _expand_has_content(markup: str) -> bool:
    if re.search(r"<(?:ac:image|ri:attachment)\b", markup, flags=re.IGNORECASE):
        return True
    body_match = RICH_TEXT_BODY_RE.search(markup)
    if not body_match:
        return False
    body = re.sub(r"<[^>]+>", "", body_match.group(1))
    return bool(html.unescape(body).strip())


def _extract_expand_attachments(markup: str) -> list[str]:
    names = [html.unescape(name).strip() for name in ATTACHMENT_FILENAME_RE.findall(markup)]
    for raw_href_name in HREF_ATTACHMENT_RE.findall(markup):
        name = urllib.parse.unquote(html.unescape(raw_href_name)).strip()
        if name not in names:
            names.append(name)
    return names


def _normalize_inline_text(markup: str) -> str:
    body_match = RICH_TEXT_BODY_RE.search(markup)
    if not body_match:
        return ""
    body = body_match.group(1)
    body = re.sub(r"<br\s*/?>", "\n", body, flags=re.IGNORECASE)
    body = re.sub(r"</p\s*>\s*<p\b[^>]*>", "\n", body, flags=re.IGNORECASE)
    body = re.sub(r"<[^>]+>", "", body)
    text = html.unescape(body).replace("\xa0", " ").replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(re.sub(r"\s+", " ", line).strip() for line in text.split("\n") if line.strip())


def _images_have_expected_height(markup: str, expected_height: int = IMAGE_LARGE_HEIGHT) -> bool:
    image_tags = IMAGE_TAG_RE.findall(markup)
    if not image_tags:
        return True
    for attrs in image_tags:
        match = IMAGE_HEIGHT_RE.search(attrs)
        if not match or int(match.group(1)) != expected_height:
            return False
    return True


def _expand_attachments_match(
    existing_markup: str,
    desired_markup: str,
    tc_name: str | None = None,
) -> bool:
    desired_files = _extract_expand_attachments(desired_markup)
    existing_files = _extract_expand_attachments(existing_markup)
    if not desired_files:
        return not existing_files and _normalize_inline_text(existing_markup) == _normalize_inline_text(desired_markup)
    if existing_files == desired_files:
        return True
    if tc_name:
        prefix = f"{tc_name}_"
        stripped_desired = [
            name.split("_", 2)[-1] if name.upper().startswith(prefix.upper()) and name.count("_") >= 2 else name
            for name in desired_files
        ]
        if existing_files == stripped_desired:
            return True
    return False


def _expand_matches_desired(
    existing_markup: str,
    desired_markup: str,
    category_key: str,
    tc_name: str | None = None,
) -> bool:
    desired_files = _extract_expand_attachments(desired_markup)
    existing_files = _extract_expand_attachments(existing_markup)

    # If desired expand has no attachment files, it is an inline text expand
    if not desired_files:
        if existing_files:
            return False
        existing_text = _normalize_inline_text(existing_markup)
        desired_text = _normalize_inline_text(desired_markup)
        return bool(desired_text) and existing_text == desired_text

    if not _images_have_expected_height(existing_markup):
        return False
    return _expand_attachments_match(existing_markup, desired_markup, tc_name=tc_name)


def _strip_tags(value: str) -> str:
    without_macros = sub_expand_macros(lambda _: "", value)
    return html.unescape(re.sub(r"<[^>]+>", " ", without_macros)).strip()


def _row_matches_tc(row_html: str, tc_name: str) -> bool:
    match = re.fullmatch(r"TC0*(\d+)", tc_name.strip(), flags=re.IGNORECASE)
    if not match:
        return False
    tc_num = int(match.group(1))
    tc_token_re = re.compile(rf"^\s*TC[\s_-]*0*{tc_num}\s*$", flags=re.IGNORECASE)
    cells = [
        _strip_tags(cell.group(0))
        for cell in re.finditer(r"<(td|th)\b[^>]*>.*?</\1\s*>", row_html, flags=re.IGNORECASE | re.DOTALL)
    ]
    if any(tc_token_re.match(cell) for cell in cells):
        return True
    if cells and "test case" in cells[0].casefold():
        return any(re.search(rf"\bTC[\s_-]*0*{tc_num}\b", cell, flags=re.IGNORECASE) for cell in cells[1:])
    return False


def _extract_row_tc_name(row_html: str) -> str | None:
    cells = [
        _strip_tags(cell.group(0))
        for cell in re.finditer(r"<(td|th)\b[^>]*>.*?</\1\s*>", row_html, flags=re.IGNORECASE | re.DOTALL)
    ]
    for cell in cells:
        match = re.match(r"^\s*TC[\s_-]*0*(\d+)\s*$", cell, flags=re.IGNORECASE)
        if match:
            return f"TC{int(match.group(1)):03d}"
    if cells and "test case" in cells[0].casefold():
        for cell in cells[1:]:
            match = re.search(r"\bTC[\s_-]*0*(\d+)\b", cell, flags=re.IGNORECASE)
            if match:
                return f"TC{int(match.group(1)):03d}"
    return None


def find_page_test_cases(storage: str) -> list[str]:
    """Return ordered list of TC names (e.g. ['TC001', 'TC002']) found in Confluence table rows."""
    found: list[str] = []
    for row in re.finditer(r"<tr\b[^>]*>.*?</tr\s*>", storage, flags=re.IGNORECASE | re.DOTALL):
        tc_name = _extract_row_tc_name(row.group(0))
        if tc_name and tc_name not in found:
            found.append(tc_name)
    return found


def _is_any_tc_header_row(row_html: str) -> bool:
    return _extract_row_tc_name(row_html) is not None


def _row_last_cell(storage: str, row_number: int, tc_name: str | None = None) -> tuple[re.Match[str], re.Match[str]]:
    rows = list(re.finditer(r"<tr\b[^>]*>.*?</tr\s*>", storage, flags=re.IGNORECASE | re.DOTALL))
    if tc_name:
        matching_indices = [idx for idx, row in enumerate(rows) if _row_matches_tc(row.group(0), tc_name)]
        if matching_indices:
            base_idx = matching_indices[0]
            next_tc_idx = len(rows)
            for idx in range(base_idx + 1, len(rows)):
                if _is_any_tc_header_row(rows[idx].group(0)):
                    next_tc_idx = idx
                    break

            row_match = None
            if row_number == 9:
                for idx in range(base_idx, next_tc_idx):
                    row_text = rows[idx].group(0)
                    cells = list(re.finditer(r"<(td|th)\b[^>]*>.*?</\1\s*>", row_text, flags=re.IGNORECASE | re.DOTALL))
                    if cells and "screen capture" in _strip_tags(cells[0].group(0)).casefold():
                        row_match = rows[idx]
                        break
            elif row_number == 10:
                for idx in range(base_idx, next_tc_idx):
                    row_text = rows[idx].group(0)
                    cells = list(re.finditer(r"<(td|th)\b[^>]*>.*?</\1\s*>", row_text, flags=re.IGNORECASE | re.DOTALL))
                    if cells:
                        first_cell_text = _strip_tags(cells[0].group(0)).casefold()
                        if "database" in first_cell_text or "log" in first_cell_text:
                            row_match = rows[idx]
                            break

            if row_match is None:
                target_idx = base_idx + row_number - 1
                if target_idx >= len(rows):
                    raise ValueError(
                        f"Table for {tc_name} starts at row {base_idx + 1}, but row {row_number} of {tc_name} is missing"
                    )
                row_match = rows[target_idx]
        elif any(_is_any_tc_header_row(row.group(0)) for row in rows):
            raise ValueError(f"Table for {tc_name} was not found on the Confluence page")
        else:
            if len(rows) < row_number:
                raise ValueError(f"Page storage contains {len(rows)} table rows; row {row_number} is required")
            row_match = rows[row_number - 1]
    else:
        if len(rows) < row_number:
            raise ValueError(f"Page storage contains {len(rows)} table rows; row {row_number} is required")
        row_match = rows[row_number - 1]

    cells = list(re.finditer(r"<(td|th)\b[^>]*>.*?</\1\s*>", row_match.group(0), flags=re.IGNORECASE | re.DOTALL))
    if not cells:
        raise ValueError(f"Table row {row_number} has no cells")
    return row_match, cells[-1]


def _reconcile_cell(cell_text: str, desired: str, tc_name: str | None = None) -> tuple[str, set[str]]:
    desired_by_key = {title.casefold(): (title, markup) for markup in find_expand_macros(desired) if (title := _expand_title(markup))}
    existing_by_key = {title.casefold(): (title, markup) for markup in find_expand_macros(cell_text) if (title := _expand_title(markup))}
    matched_keys = set(existing_by_key) & set(desired_by_key)
    missing_keys = set(desired_by_key) - matched_keys

    def replace_expand(macro_markup: str) -> str:
        title = _expand_title(macro_markup)
        if not title:
            return ""
        key = title.casefold()
        if key not in desired_by_key:
            return ""
        if _expand_matches_desired(macro_markup, desired_by_key[key][1], key, tc_name=tc_name):
            return macro_markup
        return desired_by_key[key][1]

    reconciled = sub_expand_macros(replace_expand, cell_text)
    if missing_keys:
        insertion = "".join(desired_by_key[key][1] for key in sorted(missing_keys, key=lambda k: natural_sort_key(desired_by_key[k][0])))
        cell_tag_match = re.search(r"</(td|th)\s*>\s*$", reconciled, flags=re.IGNORECASE)
        if cell_tag_match:
            insert_pos = cell_tag_match.start()
            cell_content = reconciled[:insert_pos]
            cell_closing = reconciled[insert_pos:]
            # Clean up empty placeholder paragraphs like <p><br /></p> before inserting expand macros
            cell_tag_open = re.match(r"^<(td|th)\b[^>]*>", cell_content, flags=re.IGNORECASE)
            if cell_tag_open:
                inner_body = cell_content[cell_tag_open.end():]
                if re.fullmatch(r"(\s*(&nbsp;)?\s*<p\b[^>]*>(\s*<br\s*/?>\s*|\s*&nbsp;\s*|\s*)*</p\s*>\s*(&nbsp;)?\s*|\s*(&nbsp;)?\s*)*", inner_body, flags=re.IGNORECASE):
                    cell_content = cell_content[:cell_tag_open.end()]
            reconciled = cell_content + insertion + cell_closing
        else:
            reconciled = reconciled + insertion
    populated = {
        desired_by_key[key][0]
        for key in matched_keys
        if _expand_matches_desired(existing_by_key[key][1], desired_by_key[key][1], key, tc_name=tc_name)
    }
    return reconciled, populated


def check_tc_sync_status(
    storage: str,
    rendered: dict[int, str],
    tc_name: str | None = None,
) -> tuple[bool, list[str]]:
    """Compare local desired expands against Confluence cell expands for a TC."""
    mismatched: list[str] = []
    for row_number in sorted(rendered):
        desired = rendered[row_number]
        _, cell_match = _row_last_cell(storage, row_number, tc_name=tc_name)
        cell_text = cell_match.group(0)
        desired_by_key = {title.casefold(): (title, markup) for markup in find_expand_macros(desired) if (title := _expand_title(markup))}
        existing_by_key = {title.casefold(): (title, markup) for markup in find_expand_macros(cell_text) if (title := _expand_title(markup))}
        for key, (title, desired_markup) in desired_by_key.items():
            if key not in existing_by_key:
                mismatched.append(f"{title} (belum ada di Confluence)")
            elif not _expand_matches_desired(existing_by_key[key][1], desired_markup, key, tc_name=tc_name):
                mismatched.append(f"{title} (isi belum sesuai)")
        for key, (title, _) in existing_by_key.items():
            if key not in desired_by_key:
                mismatched.append(f"{title} (tidak ada di path lokal)")
    return (len(mismatched) == 0, mismatched)


def _categories_with_existing_content(
    storage: str,
    rendered: dict[int, str],
    tc_name: str | None = None,
) -> set[str]:
    existing_content: set[str] = set()
    for row_number, desired in rendered.items():
        _, cell_match = _row_last_cell(storage, row_number, tc_name=tc_name)
        cell_text = cell_match.group(0)
        desired_by_key = {title.casefold(): (title, markup) for markup in find_expand_macros(desired) if (title := _expand_title(markup))}
        for markup in find_expand_macros(cell_text):
            title = _expand_title(markup)
            if not title:
                continue
            key = title.casefold()
            if (
                key in desired_by_key
                and key not in INLINE_TEXT_CATEGORIES
                and _expand_attachments_match(markup, desired_by_key[key][1], tc_name=tc_name)
            ):
                existing_content.add(desired_by_key[key][0])
    return existing_content


def update_table_rows(
    storage: str,
    rendered: dict[int, str],
    tc_name: str | None = None,
) -> str:
    """Reconcile row expand macros without changing matching populated expands."""
    output = storage
    for row_number in sorted(rendered, reverse=True):
        row_match, cell_match = _row_last_cell(output, row_number, tc_name=tc_name)
        cell_text = cell_match.group(0)
        reconciled, _ = _reconcile_cell(cell_text, rendered[row_number], tc_name=tc_name)
        new_row = row_match.group(0)[: cell_match.start()] + reconciled + row_match.group(0)[cell_match.end() :]
        output = output[: row_match.start()] + new_row + output[row_match.end() :]
    return output


def update_table_rows_by_tc(storage: str, rendered_by_tc: dict[str, dict[int, str]]) -> str:
    output = storage
    for tc_name, rendered in rendered_by_tc.items():
        output = update_table_rows(output, rendered, tc_name=tc_name)
    return output


# ==============================================================================
# FITUR V3: EXCEL SCENARIO READER & CONFLUENCE SCENARIO UPDATER (ROW 1 - ROW 7)
# ==============================================================================

SCENARIO_ROW_FIELDS: dict[int, tuple[str, str]] = {
    1: ("tc_number", "No. Test Case"),
    2: ("function", "Function"),
    3: ("scenario", "Scenario"),
    4: ("pre_condition", "Pre Condition"),
    5: ("input_data", "Input Data"),
    6: ("steps", "Steps"),
    7: ("expected_result", "Expected Result"),
}


@dataclass(frozen=True)
class ScenarioData:
    tc_name: str  # Normalized e.g. TC001
    tc_display: str  # Raw or normalized TC display text for Row 1 Col 2
    function: str = ""
    scenario: str = ""
    pre_condition: str = ""
    input_data: str = ""
    steps: str = ""
    expected_result: str = ""

    def row_values(self) -> dict[int, str]:
        return {
            1: self.tc_display,
            2: self.function,
            3: self.scenario,
            4: self.pre_condition,
            5: self.input_data,
            6: self.steps,
            7: self.expected_result,
        }


def _col_letter_to_index(col_str: str) -> int:
    """Convert Excel column letter (e.g. 'A' -> 1, 'Z' -> 26, 'AA' -> 27)."""
    result = 0
    for ch in col_str.strip().upper():
        if not ("A" <= ch <= "Z"):
            raise ValueError(f"Invalid column letter: {col_str}")
        result = result * 26 + (ord(ch) - ord("A") + 1)
    return result


def _col_index_to_letter(index: int) -> str:
    """Convert 1-based column index to Excel column letter (1 -> 'A', 27 -> 'AA')."""
    if index < 1:
        raise ValueError(f"Column index must be >= 1, got {index}")
    letters: list[str] = []
    while index > 0:
        index, remainder = divmod(index - 1, 26)
        letters.append(chr(ord("A") + remainder))
    return "".join(reversed(letters))


def _split_cell_ref(cell_ref: str) -> tuple[str, int]:
    """Split cell reference like 'B12' into ('B', 12)."""
    match = re.fullmatch(r"\$?([A-Za-z]+)\$?(\d+)", cell_ref.strip())
    if not match:
        raise ValueError(f"Format referensi sel Excel tidak valid: {cell_ref}")
    return match.group(1).upper(), int(match.group(2))


def _read_xlsx_bytes(xlsx_source: Path | bytes) -> io.BytesIO:
    """Read .xlsx file or raw bytes into memory, with automatic fallback if locked/open in Microsoft Excel on Windows."""
    if isinstance(xlsx_source, (bytes, bytearray)):
        return io.BytesIO(xlsx_source)
    xlsx_path = Path(xlsx_source)
    if not xlsx_path.is_file():
        raise ValueError(f"File Excel tidak ditemukan: {xlsx_path}")
    try:
        return io.BytesIO(xlsx_path.read_bytes())
    except PermissionError as err:
        if os.name == "nt":
            # Try reading a snapshot directly from the active Excel instance via SaveCopyAs
            fd, tmp_str = tempfile.mkstemp(suffix=".xlsx", prefix="agy_excel_")
            os.close(fd)
            tmp_path = Path(tmp_str)
            try:
                tmp_path.unlink(missing_ok=True)
                abs_target = str(xlsx_path.resolve()).replace("'", "''")
                target_name = xlsx_path.name.replace("'", "''")
                abs_tmp = str(tmp_path.resolve()).replace("'", "''")
                ps_script = (
                    "$ErrorActionPreference = 'Stop'; "
                    "$excel = [Runtime.InteropServices.Marshal]::GetActiveObject('Excel.Application'); "
                    "foreach ($wb in $excel.Workbooks) { "
                    f"if ($wb.FullName -ieq '{abs_target}' -or $wb.Name -ieq '{target_name}') {{ "
                    f"$wb.SaveCopyAs('{abs_tmp}'); break "
                    "} }"
                )
                subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
                    capture_output=True,
                    timeout=10,
                    check=False,
                )
                if tmp_path.is_file() and tmp_path.stat().st_size > 0:
                    data = tmp_path.read_bytes()
                    return io.BytesIO(data)
            except Exception:
                pass
            finally:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

        raise ValueError(
            f"File '{xlsx_path.name}' sedang dibuka/dikunci oleh Microsoft Excel (Permission denied). "
            f"Silakan tutup file '{xlsx_path.name}' di aplikasi Excel terlebih dahulu, lalu tekan Enter untuk mencoba lagi."
        ) from err


def build_spreadsheet_xlsx_export_url(url_or_id: str) -> str:
    """Convert a Google Spreadsheet URL, Spreadsheet ID, or direct link into an .xlsx export URL."""
    raw = url_or_id.strip()
    if not raw:
        raise ValueError("Link URL atau ID Spreadsheet tidak boleh kosong.")

    # 1. Published Google Sheet link: /spreadsheets/d/e/<PUB_ID>/...
    pub_match = re.search(r"/spreadsheets/d/e/([A-Za-z0-9-_]+)", raw)
    if pub_match:
        pub_id = pub_match.group(1)
        return f"https://docs.google.com/spreadsheets/d/e/{pub_id}/pub?output=xlsx"

    # 2. Standard Google Sheet link: /spreadsheets/d/<SPREADSHEET_ID>/...
    sheet_match = re.search(r"/spreadsheets/d/([A-Za-z0-9-_]+)", raw)
    if sheet_match:
        sheet_id = sheet_match.group(1)
        return f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=xlsx"

    # 3. Direct HTTP/HTTPS URL (e.g. OneDrive / SharePoint / direct .xlsx URL)
    if raw.lower().startswith(("http://", "https://")):
        return raw

    # 4. Raw Google Spreadsheet ID
    if re.fullmatch(r"[A-Za-z0-9-_]{15,}", raw):
        return f"https://docs.google.com/spreadsheets/d/{raw}/export?format=xlsx"

    raise ValueError(
        f"Format Link/ID Spreadsheet tidak valid: {url_or_id!r}. "
        "Masukkan URL Google Spreadsheet (contoh: https://docs.google.com/spreadsheets/d/.../edit) atau Spreadsheet ID."
    )


def fetch_spreadsheet_xlsx_bytes(url_or_id: str, timeout: int = 60) -> bytes:
    """Download a Google Spreadsheet (or online .xlsx link) as .xlsx bytes in memory."""
    export_url = build_spreadsheet_xlsx_export_url(url_or_id)
    req = urllib.request.Request(
        export_url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,*/*",
            "Connection": "close",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
    except urllib.error.HTTPError as err:
        if err.code in (401, 403):
            raise ValueError(
                "Akses ke Spreadsheet ditolak (HTTP 403/401 - Private). "
                "Pastikan di Google Spreadsheet Anda sudah klik 'Share' (Bagikan) -> "
                "ubah General Access menjadi 'Anyone with the link' (Siapa saja yang memiliki link)."
            ) from err
        if err.code == 404:
            raise ValueError(
                f"Spreadsheet tidak ditemukan (HTTP 404). Periksa kembali Link URL atau ID Spreadsheet: {url_or_id}"
            ) from err
        raise ValueError(f"Gagal mengunduh Spreadsheet (HTTP {err.code}): {err.reason}") from err
    except (urllib.error.URLError, http.client.HTTPException, OSError, TimeoutError) as err:
        reason = getattr(err, "reason", err)
        raise ValueError(f"Gagal terhubung ke Spreadsheet: {reason}") from err

    # Verify ZIP / XLSX magic header (PK\x03\x04)
    if not data.startswith(b"PK\x03\x04"):
        raise ValueError(
            "Spreadsheet tidak dapat diunduh sebagai file Excel karena masih terkunci/Private (meminta Login Google). "
            "Silakan buka Google Spreadsheet -> klik 'Share' (Bagikan) -> "
            "ubah General Access menjadi 'Anyone with the link' (Siapa saja yang memiliki link -> Viewer), lalu coba lagi."
        )
    return data


def list_excel_sheets(xlsx_source: Path | bytes) -> list[str]:
    """Return ordered list of worksheet names in an .xlsx file or bytes stream without external dependencies."""
    raw_stream = _read_xlsx_bytes(xlsx_source)
    try:
        with zipfile.ZipFile(raw_stream, "r") as zf:
            if "xl/workbook.xml" not in zf.namelist():
                raise ValueError("Sumber data bukan format .xlsx yang valid")
            wb_xml = zf.read("xl/workbook.xml")
    except zipfile.BadZipFile as err:
        raise ValueError("Data Excel/Spreadsheet rusak atau bukan format .xlsx yang valid") from err

    root = ET.fromstring(wb_xml)
    sheets: list[str] = []
    for elem in root.iter():
        if elem.tag.endswith("}sheet") or elem.tag == "sheet":
            name = elem.attrib.get("name")
            if name:
                sheets.append(name)
    if not sheets:
        raise ValueError("Tidak ada sheet yang ditemukan di dalam Excel/Spreadsheet")
    return sheets


def read_excel_sheet_cells(xlsx_source: Path | bytes, sheet_name: str) -> tuple[dict[tuple[str, int], str], int]:
    """Read all cell values from a worksheet in an .xlsx file or bytes stream.

    Returns (cells_dict, max_row) where cells_dict maps (col_letter, row_num) -> string value.
    Automatically propagates values across merged cell ranges.
    """
    raw_stream = _read_xlsx_bytes(xlsx_source)
    with zipfile.ZipFile(raw_stream, "r") as zf:
        namelist = set(zf.namelist())
        wb_root = ET.fromstring(zf.read("xl/workbook.xml"))

        # Map r:id -> sheet target path
        rels_map: dict[str, str] = {}
        rels_path = "xl/_rels/workbook.xml.rels"
        if rels_path in namelist:
            rels_root = ET.fromstring(zf.read(rels_path))
            for rel in rels_root.iter():
                if rel.tag.endswith("}Relationship") or rel.tag == "Relationship":
                    r_id = rel.attrib.get("Id", "")
                    target = rel.attrib.get("Target", "")
                    if r_id and target:
                        if target.startswith("/"):
                            rels_map[r_id] = target.lstrip("/")
                        else:
                            rels_map[r_id] = posixpath.normpath(posixpath.join("xl", target))

        target_sheet_path: str | None = None
        sheet_index = 0
        for elem in wb_root.iter():
            if elem.tag.endswith("}sheet") or elem.tag == "sheet":
                sheet_index += 1
                name = elem.attrib.get("name", "")
                if name == sheet_name or name.casefold() == sheet_name.strip().casefold():
                    # Find r:id attribute
                    r_id = None
                    for k, v in elem.attrib.items():
                        if k.endswith("}id") or k == "r:id" or k == "id":
                            r_id = v
                            break
                    if r_id and r_id in rels_map:
                        target_sheet_path = rels_map[r_id]
                    else:
                        candidate = f"xl/worksheets/sheet{sheet_index}.xml"
                        if candidate in namelist:
                            target_sheet_path = candidate
                    break

        if not target_sheet_path or target_sheet_path not in namelist:
            raise ValueError(f"Sheet {sheet_name!r} tidak ditemukan di dalam Excel/Spreadsheet")

        # Read sharedStrings.xml if present
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in namelist:
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_root:
                if si.tag.endswith("}si") or si.tag == "si":
                    parts: list[str] = []
                    for node in si.iter():
                        if node.tag.endswith("}t") or node.tag == "t":
                            if node.text:
                                parts.append(node.text)
                    shared_strings.append("".join(parts))

        sheet_root = ET.fromstring(zf.read(target_sheet_path))

    cells: dict[tuple[str, int], str] = {}
    max_row = 0

    for row_elem in sheet_root.iter():
        if not (row_elem.tag.endswith("}row") or row_elem.tag == "row"):
            continue
        r_attr = row_elem.attrib.get("r")
        row_num = int(r_attr) if (r_attr and r_attr.isdigit()) else (max_row + 1)
        if row_num > max_row:
            max_row = row_num

        col_counter = 0
        for c_elem in row_elem:
            if not (c_elem.tag.endswith("}c") or c_elem.tag == "c"):
                continue
            col_counter += 1
            cell_ref = c_elem.attrib.get("r", "")
            if cell_ref:
                try:
                    col_letter, c_row = _split_cell_ref(cell_ref)
                    row_num = c_row
                    col_counter = _col_letter_to_index(col_letter)
                except ValueError:
                    col_letter = _col_index_to_letter(col_counter)
            else:
                col_letter = _col_index_to_letter(col_counter)

            cell_type = c_elem.attrib.get("t", "")
            val_text = ""
            if cell_type == "inlineStr":
                parts = []
                for node in c_elem.iter():
                    if (node.tag.endswith("}t") or node.tag == "t") and node.text:
                        parts.append(node.text)
                val_text = "".join(parts)
            else:
                v_node = None
                for child in c_elem:
                    if child.tag.endswith("}v") or child.tag == "v":
                        v_node = child
                        break
                if v_node is not None and v_node.text is not None:
                    raw_val = v_node.text
                    if cell_type == "s":
                        idx = int(raw_val)
                        val_text = shared_strings[idx] if 0 <= idx < len(shared_strings) else raw_val
                    elif cell_type == "b":
                        val_text = "TRUE" if raw_val == "1" else "FALSE"
                    else:
                        # Clean float representation of integers like "1.0" -> "1" if appropriate
                        val_text = raw_val
            if val_text != "":
                cells[(col_letter, row_num)] = val_text
                if row_num > max_row:
                    max_row = row_num

    # Handle merged cells so merged rows (e.g. Function or Scenario merged vertically) inherit top-left value
    for merge_elem in sheet_root.iter():
        if merge_elem.tag.endswith("}mergeCell") or merge_elem.tag == "mergeCell":
            ref = merge_elem.attrib.get("ref", "")
            if ":" in ref:
                start_ref, end_ref = ref.split(":", 1)
                try:
                    c1, r1 = _split_cell_ref(start_ref)
                    c2, r2 = _split_cell_ref(end_ref)
                    top_val = cells.get((c1, r1), "")
                    if top_val != "":
                        idx1 = _col_letter_to_index(c1)
                        idx2 = _col_letter_to_index(c2)
                        for c_idx in range(min(idx1, idx2), max(idx1, idx2) + 1):
                            c_let = _col_index_to_letter(c_idx)
                            for r_idx in range(min(r1, r2), max(r1, r2) + 1):
                                if (c_let, r_idx) not in cells:
                                    cells[(c_let, r_idx)] = top_val
                except ValueError:
                    pass

    return cells, max_row


def parse_excel_column_row_spec(
    spec: str,
    default_start_row: int | None = None,
    default_end_row: int | None = None,
) -> tuple[str, int, int]:
    """Parse flexible user input for Excel column & row range.

    Supported formats:
      - 'B2-B97' or 'B2:B97' or 'B2..B97' or 'B2 s/d B97' -> ('B', 2, 97)
      - 'B 2-97' or 'B: 2-97' or 'B, 2-97' or 'B2-97'     -> ('B', 2, 97)
      - 'B2'                                              -> ('B', 2, 2)
      - 'B' (with default_start_row & default_end_row)    -> ('B', default_start_row, default_end_row)
    """
    cleaned = spec.strip()
    if not cleaned:
        raise ValueError("Spesifikasi kolom/row Excel tidak boleh kosong")

    # Pattern 1: B2-B97, B2:B97, B2..B97, B2 s/d B97
    m = re.fullmatch(
        r"\$?([A-Za-z]+)\$?(\d+)\s*(?:[-:]|\.\.|s/?d|to|sampai)\s*\$?([A-Za-z]*)\$?(\d+)",
        cleaned,
        flags=re.IGNORECASE,
    )
    if m:
        col1 = m.group(1).upper()
        row1 = int(m.group(2))
        col2 = (m.group(3) or col1).upper()
        row2 = int(m.group(4))
        if col1 != col2:
            raise ValueError(f"Kolom awal ({col1}) dan kolom akhir ({col2}) harus berada di kolom yang sama: {spec}")
        if row1 > row2:
            raise ValueError(f"Row awal ({row1}) tidak boleh lebih besar dari row akhir ({row2}): {spec}")
        return col1, row1, row2

    # Pattern 2: 'B 2-97' or 'B, 2:97' or 'Kolom B Row 2-97'
    m = re.fullmatch(
        r"(?:kolom\s+)?\$?([A-Za-z]+)\s*[,:\s]\s*(?:row\s+)?(\d+)\s*(?:[-:]|\.\.|s/?d|to|sampai)\s*(\d+)",
        cleaned,
        flags=re.IGNORECASE,
    )
    if m:
        col = m.group(1).upper()
        row1 = int(m.group(2))
        row2 = int(m.group(3))
        if row1 > row2:
            raise ValueError(f"Row awal ({row1}) tidak boleh lebih besar dari row akhir ({row2}): {spec}")
        return col, row1, row2

    # Pattern 3: Single cell e.g. 'B2' or 'Kolom B Row 2'
    m = re.fullmatch(r"(?:kolom\s+)?\$?([A-Za-z]+)\s*(?:row\s+)?\$?(\d+)", cleaned, flags=re.IGNORECASE)
    if m:
        col = m.group(1).upper()
        row1 = int(m.group(2))
        return col, row1, row1

    # Pattern 4: Column letter only e.g. 'B'
    m = re.fullmatch(r"(?:kolom\s+)?\$?([A-Za-z]+)", cleaned, flags=re.IGNORECASE)
    if m:
        if default_start_row is None or default_end_row is None:
            raise ValueError(
                f"Input {spec!r} hanya menyebutkan kolom ({m.group(1).upper()}). "
                "Harap sertakan nomor row (contoh: B2-B97 atau B2)."
            )
        return m.group(1).upper(), default_start_row, default_end_row

    raise ValueError(
        f"Format kolom & row {spec!r} tidak dikenali. "
        "Gunakan format seperti 'B2-B97', 'B 2-97', 'B2', atau huruf kolom 'B'."
    )


def normalize_tc_id(raw_value: str) -> str | None:
    """Normalize a cell value like 'TC001', 'TC-1', 'TC 12', or '1' into 'TC001'."""
    text = raw_value.strip()
    if not text:
        return None
    m = re.search(r"\bTC[\s_-]*0*(\d+)\b", text, flags=re.IGNORECASE)
    if m:
        return f"TC{int(m.group(1)):03d}"
    if re.fullmatch(r"0*(\d+)(?:\.0+)?", text):
        num = int(float(text))
        if num > 0:
            return f"TC{num:03d}"
    return None


def extract_scenarios_from_excel(
    cells: dict[tuple[str, int], str],
    field_specs: dict[str, str],
    default_start_row: int | None = None,
    default_end_row: int | None = None,
) -> list[ScenarioData]:
    """Extract ScenarioData list from Excel cells using user-specified column/row specs.

    field_specs keys:
      'tc_number', 'function', 'scenario', 'pre_condition', 'input_data', 'steps', 'expected_result'
    """
    tc_spec_str = field_specs.get("tc_number", "").strip()
    if not tc_spec_str:
        raise ValueError(" Pengaturan Kolom & Row untuk 'No. Test Case' wajib diisi.")

    tc_col, tc_start, tc_end = parse_excel_column_row_spec(tc_spec_str, default_start_row, default_end_row)
    start_row = tc_start
    end_row = tc_end
    num_rows = end_row - start_row + 1

    # Parse specs for the remaining 6 fields
    parsed_fields: dict[str, tuple[str, int, int] | None] = {}
    for key in ("function", "scenario", "pre_condition", "input_data", "steps", "expected_result"):
        raw = field_specs.get(key, "").strip()
        if not raw or raw.lower() in {"-", "skip", "none", "kosong"}:
            parsed_fields[key] = None
        else:
            parsed_fields[key] = parse_excel_column_row_spec(raw, start_row, end_row)

    def _get_field_val(key: str, offset: int) -> str:
        spec_tuple = parsed_fields.get(key)
        if spec_tuple is None:
            return ""
        col, f_start, f_end = spec_tuple
        if f_start == f_end:
            # Single cell fixed value for all TCs (e.g. Function in B2)
            return cells.get((col, f_start), "").strip()
        target_row = f_start + offset
        if target_row > f_end:
            return ""
        return cells.get((col, target_row), "").strip()

    scenarios: list[ScenarioData] = []
    seen_tcs: set[str] = set()
    for offset in range(num_rows):
        r = start_row + offset
        raw_tc = cells.get((tc_col, r), "").strip()
        if not raw_tc:
            continue
        tc_name = normalize_tc_id(raw_tc)
        if not tc_name:
            continue
        if tc_name in seen_tcs:
            # Override previous entry if duplicate row exists or keep latest
            scenarios = [s for s in scenarios if s.tc_name != tc_name]
        seen_tcs.add(tc_name)
        scenarios.append(
            ScenarioData(
                tc_name=tc_name,
                tc_display=tc_name,
                function=_get_field_val("function", offset),
                scenario=_get_field_val("scenario", offset),
                pre_condition=_get_field_val("pre_condition", offset),
                input_data=_get_field_val("input_data", offset),
                steps=_get_field_val("steps", offset),
                expected_result=_get_field_val("expected_result", offset),
            )
        )

    return sorted(scenarios, key=lambda s: tc_sort_key(s.tc_name))


def _render_scenario_cell_html(text: str) -> str:
    """Render plain text (possibly multiline) into Confluence storage <p>...</p> markup."""
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not cleaned:
        return "<p><br /></p>"
    escaped = html.escape(cleaned)
    escaped_with_br = escaped.replace("\n", "<br />")
    return f"<p>{escaped_with_br}</p>"


def _normalize_cell_plain_text(cell_html: str) -> str:
    """Normalize Confluence table cell HTML to comparable plain text."""
    body = re.sub(r"^<(td|th)\b[^>]*>|</(td|th)\s*>\s*$", "", cell_html.strip(), flags=re.IGNORECASE)
    body = re.sub(r"<br\s*/?>", "\n", body, flags=re.IGNORECASE)
    body = re.sub(r"</p\s*>\s*<p\b[^>]*>", "\n", body, flags=re.IGNORECASE)
    body = re.sub(r"</li\s*>", "\n", body, flags=re.IGNORECASE)
    body = re.sub(r"<[^>]+>", "", body)
    unescaped = html.unescape(body).replace("\xa0", " ").replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in unescaped.split("\n")]
    return "\n".join(line for line in lines if line != "")


SCENARIO_LABEL_HINTS: dict[int, tuple[str, ...]] = {
    1: ("no. test case", "no test case", "nomor tc", "test case"),
    2: ("function", "fungsi", "fitur"),
    3: ("scenario", "skenario"),
    4: ("pre condition", "pre-condition", "precondition", "kondisi awal"),
    5: ("input data", "data input"),
    6: ("steps", "step", "langkah", "test steps"),
    7: ("expected result", "expected", "ekspektasi"),
}


def _scenario_row_second_cell(
    storage: str,
    row_number: int,
    tc_name: str,
) -> tuple[re.Match[str], re.Match[str]]:
    """Locate (row_match, second_cell_match) for row 1..7 of a specific TC table."""
    if not (1 <= row_number <= 7):
        raise ValueError(f"Scenario row_number must be between 1 and 7, got {row_number}")

    rows = list(re.finditer(r"<tr\b[^>]*>.*?</tr\s*>", storage, flags=re.IGNORECASE | re.DOTALL))
    matching_indices = [idx for idx, row in enumerate(rows) if _row_matches_tc(row.group(0), tc_name)]
    if not matching_indices:
        raise ValueError(f"Table for {tc_name} was not found on the Confluence page")

    base_idx = matching_indices[0]
    next_tc_idx = len(rows)
    for idx in range(base_idx + 1, len(rows)):
        if _is_any_tc_header_row(rows[idx].group(0)):
            next_tc_idx = idx
            break

    row_match: re.Match[str] | None = None
    if row_number == 1:
        row_match = rows[base_idx]
    else:
        hints = SCENARIO_LABEL_HINTS.get(row_number, ())
        for idx in range(base_idx + 1, next_tc_idx):
            r_text = rows[idx].group(0)
            r_cells = list(re.finditer(r"<(td|th)\b[^>]*>.*?</\1\s*>", r_text, flags=re.IGNORECASE | re.DOTALL))
            if r_cells:
                first_col = _strip_tags(r_cells[0].group(0)).casefold()
                if any(first_col == h or h in first_col for h in hints):
                    row_match = rows[idx]
                    break
        if row_match is None:
            target_idx = base_idx + row_number - 1
            if target_idx >= next_tc_idx or target_idx >= len(rows):
                raise ValueError(f"Table for {tc_name} is missing row {row_number}")
            row_match = rows[target_idx]

    cells = list(re.finditer(r"<(td|th)\b[^>]*>.*?</\1\s*>", row_match.group(0), flags=re.IGNORECASE | re.DOTALL))
    if len(cells) < 2:
        raise ValueError(f"Table row {row_number} for {tc_name} has fewer than 2 columns")
    return row_match, cells[1]


def _replace_cell_inner_html(cell_html: str, new_inner_html: str) -> str:
    """Replace the inner content of a <td>...</td> or <th>...</th> cell while preserving its tag attributes."""
    open_match = re.match(r"^<(td|th)\b[^>]*>", cell_html, flags=re.IGNORECASE)
    close_match = re.search(r"</(td|th)\s*>\s*$", cell_html, flags=re.IGNORECASE)
    if open_match and close_match:
        return cell_html[: open_match.end()] + new_inner_html + cell_html[close_match.start() :]
    return f"<td>{new_inner_html}</td>"


LAYOUT_SECTION_RE = re.compile(
    r"<ac:layout-section\b[^>]*>.*?</ac:layout-section\s*>",
    flags=re.IGNORECASE | re.DOTALL,
)
LAYOUT_CELL_RE = re.compile(
    r"(<ac:layout-cell\b[^>]*>)(.*?)(</ac:layout-cell\s*>)",
    flags=re.IGNORECASE | re.DOTALL,
)
TABLE_RE = re.compile(
    r"<table\b[^>]*>.*?</table\s*>",
    flags=re.IGNORECASE | re.DOTALL,
)


def _is_empty_layout_section(section_html: str) -> bool:
    """Return True if a Confluence <ac:layout-section> contains no tables, macros, images, or text."""
    if re.search(r"<(?:table|ac:structured-macro|ac:image|ri:attachment)\b", section_html, flags=re.IGNORECASE):
        return False
    return _strip_tags(section_html) == ""


def _table_matches_tc(table_html: str, tc_name: str) -> bool:
    """Return True if the given <table>...</table> belongs to tc_name."""
    for row in re.finditer(r"<tr\b[^>]*>.*?</tr\s*>", table_html, flags=re.IGNORECASE | re.DOTALL):
        if _row_matches_tc(row.group(0), tc_name):
            return True
    return False


def _is_tc_in_own_section(storage: str, tc_name: str) -> bool:
    """Return True if tc_name's table is inside an <ac:layout-section> and is the ONLY table in that section."""
    sections = list(LAYOUT_SECTION_RE.finditer(storage))
    if not sections:
        # If the page has multiple tables and no sections at all, it is not yet in 1-table-1-section layout
        all_tables = list(TABLE_RE.finditer(storage))
        return len(all_tables) <= 1 and "<ac:layout" in storage.casefold()

    for sec in sections:
        sec_html = sec.group(0)
        sec_tables = list(TABLE_RE.finditer(sec_html))
        for tbl in sec_tables:
            if _table_matches_tc(tbl.group(0), tc_name):
                return len(sec_tables) == 1
    return False


def _find_empty_template_table_row_index(rows: list[re.Match[str]]) -> int | None:
    """Return the starting row index of an empty template TC table (where 'No. Test Case' Col 2 is blank)."""
    for idx, r_match in enumerate(rows):
        cells = list(re.finditer(r"<(td|th)\b[^>]*>.*?</\1\s*>", r_match.group(0), flags=re.IGNORECASE | re.DOTALL))
        if len(cells) >= 2:
            c0 = _strip_tags(cells[0].group(0)).casefold()
            c1 = _strip_tags(cells[1].group(0)).strip()
            if "test case" in c0 and not c1 and idx + 6 < len(rows):
                return idx
    return None


def count_empty_layout_sections(storage: str) -> int:
    """Count how many empty <ac:layout-section> blocks exist on the page (plus any empty template tables)."""
    sections = list(LAYOUT_SECTION_RE.finditer(storage))
    empty_sec_count = sum(1 for sec in sections if _is_empty_layout_section(sec.group(0)))
    rows = list(re.finditer(r"<tr\b[^>]*>.*?</tr\s*>", storage, flags=re.IGNORECASE | re.DOTALL))
    if _find_empty_template_table_row_index(rows) is not None:
        empty_sec_count += 1
    return empty_sec_count


def check_tc_scenario_sync_status(storage: str, scenario: ScenarioData) -> tuple[bool, list[str], bool]:
    """Check whether a TC's rows 1..7 on Confluence match ScenarioData AND the table is inside its own section.

    Returns (is_synced, mismatched_field_labels, exists_on_page).
    """
    page_tcs = find_page_test_cases(storage)
    if scenario.tc_name not in page_tcs:
        return False, ["Tabel TC belum ada di Confluence"], False

    mismatches: list[str] = []
    if not _is_tc_in_own_section(storage, scenario.tc_name):
        mismatches.append("Tabel berada di luar section (akan dipindahkan ke 1 section tersendiri)")

    row_vals = scenario.row_values()
    for row_num in range(1, 8):
        _, label = SCENARIO_ROW_FIELDS[row_num]
        desired_val = row_vals[row_num].strip()
        try:
            _, cell_match = _scenario_row_second_cell(storage, row_num, scenario.tc_name)
        except ValueError:
            mismatches.append(f"{label} (baris tidak ditemukan)")
            continue
        existing_val = _normalize_cell_plain_text(cell_match.group(0))
        desired_norm = _normalize_cell_plain_text(_render_scenario_cell_html(desired_val))
        if existing_val != desired_norm:
            mismatches.append(label)

    return len(mismatches) == 0, mismatches, True


def _build_new_tc_table_html(storage: str, scenario: ScenarioData) -> str:
    """Build a new 10-row TC table HTML for a TC that does not yet exist on the page.

    If the page already contains a TC table, clones its structure/classes for visual consistency;
    otherwise generates a clean standard 10-row Confluence table.
    """
    row_vals = scenario.row_values()
    tables = list(TABLE_RE.finditer(storage))
    template_table: str | None = None
    for tbl in reversed(tables):
        if _extract_row_tc_name(tbl.group(0)) is not None:
            template_table = tbl.group(0)
            break

    if template_table:
        t_rows = list(re.finditer(r"<tr\b[^>]*>.*?</tr\s*>", template_table, flags=re.IGNORECASE | re.DOTALL))
        if len(t_rows) >= 10:
            new_table = template_table
            # Update rows 1..7 with scenario data, reset row 8 strikethrough if any, clear rows 9 & 10
            for r_idx in range(len(t_rows) - 1, -1, -1):
                r_num = r_idx + 1
                r_match = t_rows[r_idx]
                r_html = r_match.group(0)
                c_matches = list(re.finditer(r"<(td|th)\b[^>]*>.*?</\1\s*>", r_html, flags=re.IGNORECASE | re.DOTALL))
                if len(c_matches) >= 2:
                    first_label = _strip_tags(c_matches[0].group(0)).casefold()
                    if 1 <= r_num <= 7:
                        new_cell = _replace_cell_inner_html(
                            c_matches[1].group(0),
                            _render_scenario_cell_html(row_vals[r_num]),
                        )
                        new_r_html = r_html[: c_matches[1].start()] + new_cell + r_html[c_matches[1].end() :]
                        new_table = new_table[: r_match.start()] + new_r_html + new_table[r_match.end() :]
                    elif r_num == 8 or first_label == "result":
                        clean_result_cell = re.sub(
                            r"</?(?:del|s|strike)\b[^>]*>",
                            "",
                            c_matches[1].group(0),
                            flags=re.IGNORECASE,
                        )
                        new_r_html = r_html[: c_matches[1].start()] + clean_result_cell + r_html[c_matches[1].end() :]
                        new_table = new_table[: r_match.start()] + new_r_html + new_table[r_match.end() :]
                    elif r_num >= 9 or "screen capture" in first_label or "database" in first_label or "log" in first_label:
                        new_cell = _replace_cell_inner_html(c_matches[-1].group(0), "<p><br /></p>")
                        new_r_html = r_html[: c_matches[-1].start()] + new_cell + r_html[c_matches[-1].end() :]
                        new_table = new_table[: r_match.start()] + new_r_html + new_table[r_match.end() :]
            return new_table

    # Fallback: clean standard 10-row Confluence table
    rows_html: list[str] = []
    for r_num in range(1, 8):
        _, label = SCENARIO_ROW_FIELDS[r_num]
        cell_body = _render_scenario_cell_html(row_vals[r_num])
        rows_html.append(f"<tr><td><p><strong>{html.escape(label)}</strong></p></td><td>{cell_body}</td></tr>")
    rows_html.append(
        "<tr><td><p><strong>Result</strong></p></td>"
        "<td><p>PASS | FAILED</p><p><em>*) coret salah satu melalui menu strikethrough pada toolbar confluence</em></p></td></tr>"
    )
    rows_html.append("<tr><td><p><strong>Screen Capture</strong></p></td><td><p><br /></p></td></tr>")
    rows_html.append("<tr><td><p><strong>Log &amp; Database</strong></p></td><td><p><br /></p></td></tr>")
    return "<table><tbody>" + "".join(rows_html) + "</tbody></table>"


def _insert_table_into_layout_section(storage: str, table_html: str) -> str:
    """Place a TC table into the Confluence page obeying the 1-table-per-section rule:

    1. If an empty <ac:layout-section> already exists (preferring empty sections after the last TC section),
       insert the table directly into that empty section's <ac:layout-cell>.
    2. If no empty <ac:layout-section> exists, create a new <ac:layout-section> right below the last section.
    """
    sections = list(LAYOUT_SECTION_RE.finditer(storage))
    if sections:
        last_tc_sec_idx = -1
        for idx, sec in enumerate(sections):
            if _extract_row_tc_name(sec.group(0)) is not None or "<table" in sec.group(0).casefold():
                last_tc_sec_idx = idx

        target_sec: re.Match[str] | None = None
        for idx in range(last_tc_sec_idx + 1, len(sections)):
            if _is_empty_layout_section(sections[idx].group(0)):
                target_sec = sections[idx]
                break
        if target_sec is None:
            for idx in range(0, max(0, last_tc_sec_idx + 1)):
                if _is_empty_layout_section(sections[idx].group(0)):
                    target_sec = sections[idx]
                    break

        if target_sec is not None:
            sec_html = target_sec.group(0)
            cell_match = LAYOUT_CELL_RE.search(sec_html)
            if cell_match:
                updated_sec = (
                    sec_html[: cell_match.start(2)]
                    + table_html
                    + sec_html[cell_match.end(2) :]
                )
            else:
                close_sec = re.search(r"</ac:layout-section\s*>$", sec_html, flags=re.IGNORECASE)
                if close_sec:
                    updated_sec = (
                        sec_html[: close_sec.start()]
                        + f"<ac:layout-cell>{table_html}</ac:layout-cell>"
                        + sec_html[close_sec.start() :]
                    )
                else:
                    updated_sec = sec_html
            return storage[: target_sec.start()] + updated_sec + storage[target_sec.end() :]

        # No empty section available -> create a new <ac:layout-section> right below the last section
        ref_sec_idx = last_tc_sec_idx if last_tc_sec_idx >= 0 else (len(sections) - 1)
        ref_sec_html = sections[ref_sec_idx].group(0)
        open_tag_match = re.match(r"<ac:layout-section\b[^>]*>", ref_sec_html, flags=re.IGNORECASE)
        if open_tag_match and 'ac:type="single"' in open_tag_match.group(0).casefold():
            open_tag = open_tag_match.group(0)
        else:
            open_tag = '<ac:layout-section ac:type="single">'
        new_section_html = f"{open_tag}<ac:layout-cell>{table_html}</ac:layout-cell></ac:layout-section>"
        last_sec = sections[-1]
        return storage[: last_sec.end()] + new_section_html + storage[last_sec.end() :]

    close_layout = re.search(r"</ac:layout\s*>", storage, flags=re.IGNORECASE)
    if close_layout:
        new_section_html = (
            f'<ac:layout-section ac:type="single"><ac:layout-cell>{table_html}</ac:layout-cell></ac:layout-section>'
        )
        return storage[: close_layout.start()] + new_section_html + storage[close_layout.start() :]

    # If the page has no <ac:layout> at all yet, wrap each existing table in its own section and add the new section
    existing_tables = list(TABLE_RE.finditer(storage))
    if existing_tables:
        sec_parts: list[str] = []
        last_pos = 0
        for tbl in existing_tables:
            before = storage[last_pos : tbl.start()].strip()
            if before and _strip_tags(before):
                sec_parts.append(
                    f'<ac:layout-section ac:type="single"><ac:layout-cell>{before}</ac:layout-cell></ac:layout-section>'
                )
            sec_parts.append(
                f'<ac:layout-section ac:type="single"><ac:layout-cell>{tbl.group(0)}</ac:layout-cell></ac:layout-section>'
            )
            last_pos = tbl.end()
        after = storage[last_pos:].strip()
        if after and _strip_tags(after):
            sec_parts.append(
                f'<ac:layout-section ac:type="single"><ac:layout-cell>{after}</ac:layout-cell></ac:layout-section>'
            )
        sec_parts.append(
            f'<ac:layout-section ac:type="single"><ac:layout-cell>{table_html}</ac:layout-cell></ac:layout-section>'
        )
        return "<ac:layout>" + "".join(sec_parts) + "</ac:layout>"

    cleaned_existing = storage.strip()
    if cleaned_existing and _strip_tags(cleaned_existing):
        return (
            "<ac:layout>"
            f'<ac:layout-section ac:type="single"><ac:layout-cell>{cleaned_existing}</ac:layout-cell></ac:layout-section>'
            f'<ac:layout-section ac:type="single"><ac:layout-cell>{table_html}</ac:layout-cell></ac:layout-section>'
            "</ac:layout>"
        )
    return f'<ac:layout><ac:layout-section ac:type="single"><ac:layout-cell>{table_html}</ac:layout-cell></ac:layout-section></ac:layout>'


def _relocate_tc_table_into_own_section(storage: str, tc_name: str) -> str:
    """If tc_name's table is outside <ac:layout-section> or sharing a section, move it into its own section."""
    if _is_tc_in_own_section(storage, tc_name):
        return storage

    for tbl_match in TABLE_RE.finditer(storage):
        if _table_matches_tc(tbl_match.group(0), tc_name):
            tbl_html = tbl_match.group(0)
            start_pos = tbl_match.start()
            # Also strip any leading <p><br /></p> placeholder immediately preceding the misplaced table
            prefix = storage[:start_pos]
            trailing_br = re.search(r"(?:\s*<p\b[^>]*>(?:\s*<br\s*/?>\s*|\s*&nbsp;\s*)*</p\s*>\s*)+$", prefix, flags=re.IGNORECASE)
            if trailing_br and not prefix[: trailing_br.start()].endswith("<ac:layout-cell>"):
                start_pos = trailing_br.start()
            without_table = storage[:start_pos] + storage[tbl_match.end() :]
            return _insert_table_into_layout_section(without_table, tbl_html)

    return storage


def update_tc_scenario_rows(storage: str, scenario: ScenarioData) -> str:
    """Update rows 1..7 column 2 for an existing TC table, or create table in an empty/new section if not found."""
    page_tcs = find_page_test_cases(storage)
    row_vals = scenario.row_values()

    if scenario.tc_name in page_tcs:
        output = storage
        for row_num in range(7, 0, -1):
            row_match, cell_match = _scenario_row_second_cell(output, row_num, scenario.tc_name)
            desired_html = _render_scenario_cell_html(row_vals[row_num])
            new_cell = _replace_cell_inner_html(cell_match.group(0), desired_html)
            new_row = row_match.group(0)[: cell_match.start()] + new_cell + row_match.group(0)[cell_match.end() :]
            output = output[: row_match.start()] + new_row + output[row_match.end() :]
        if not _is_tc_in_own_section(output, scenario.tc_name):
            output = _relocate_tc_table_into_own_section(output, scenario.tc_name)
        return output

    # Check if there is an empty template table on the page (Row 1 Col 1 is "No. Test Case" and Col 2 is empty)
    rows = list(re.finditer(r"<tr\b[^>]*>.*?</tr\s*>", storage, flags=re.IGNORECASE | re.DOTALL))
    empty_tbl_idx = _find_empty_template_table_row_index(rows)
    if empty_tbl_idx is not None:
        output = storage
        for offset in range(6, -1, -1):
            row_num = offset + 1
            cur_rows = list(re.finditer(r"<tr\b[^>]*>.*?</tr\s*>", output, flags=re.IGNORECASE | re.DOTALL))
            target_r = cur_rows[empty_tbl_idx + offset]
            t_cells = list(re.finditer(r"<(td|th)\b[^>]*>.*?</\1\s*>", target_r.group(0), flags=re.IGNORECASE | re.DOTALL))
            if len(t_cells) >= 2:
                desired_html = _render_scenario_cell_html(row_vals[row_num])
                new_cell = _replace_cell_inner_html(t_cells[1].group(0), desired_html)
                new_r = target_r.group(0)[: t_cells[1].start()] + new_cell + target_r.group(0)[t_cells[1].end() :]
                output = output[: target_r.start()] + new_r + output[target_r.end() :]
        if not _is_tc_in_own_section(output, scenario.tc_name):
            output = _relocate_tc_table_into_own_section(output, scenario.tc_name)
        return output

    # Otherwise build a new TC table and insert it into an existing empty section or a new section below
    new_table_html = _build_new_tc_table_html(storage, scenario)
    return _insert_table_into_layout_section(storage, new_table_html)


def update_scenarios_by_tc(storage: str, scenarios: Iterable[ScenarioData]) -> str:
    output = storage
    for sc in scenarios:
        output = update_tc_scenario_rows(output, sc)
    return output


DEFAULT_BASE_URL = "https://confluence.bri.co.id"
DEFAULT_ROOT_PATH = r"C:\Users\OneDrive\Documents"


def build_parser() -> argparse.ArgumentParser:
    default_root = os.getenv("PATH_ROOT_EVIDENCE")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(default_root) if default_root else None,
        help="Evidence root containing TCxxx folders (default: $env:PATH_ROOT_EVIDENCE)",
    )
    parser.add_argument("--select", help="TC selector: TC001, TC001,TC003, TC001-TC005, atau all")
    parser.add_argument("--base-url", default=os.getenv("CONFLUENCE_BASE_URL", DEFAULT_BASE_URL), help="Confluence base URL")
    parser.add_argument("--page-id", default=os.getenv("CONFLUENCE_PAGE_ID"))
    parser.add_argument("--token", default=os.getenv("CONFLUENCE_TOKEN"), help="Token or username:token")
    parser.add_argument("--username", default=os.getenv("CONFLUENCE_USERNAME"))
    parser.add_argument("--preview", type=Path, help="Write rendered storage to a local file; do not call Confluence")
    parser.add_argument("--dry-run", action="store_true", help="List files and render changes without uploading")
    parser.add_argument("--batch-size", type=int, default=5, help="Batch size for bulk TC updates (default: 5)")
    return parser


def execute_upload(
    *,
    root: Path,
    select: str,
    base_url: str | None,
    page_id: str,
    token: str | None,
    username: str | None = None,
    preview: Path | None = None,
    dry_run: bool = False,
    batch_size: int = 5,
) -> int:
    if not root.is_dir():
        raise ValueError(f"Evidence root does not exist: {root}")
    tc_dirs = [path for path in root.iterdir() if path.is_dir() and re.fullmatch(r"TC\d+", path.name, re.IGNORECASE)]
    selected = parse_selection(select, (path.name for path in tc_dirs))
    if not selected:
        raise ValueError("Tidak ada TC yang dipilih. Upload dibatalkan.")
    evidence_by_tc = {tc: collect_evidence(root / tc, tc_name=tc) for tc in selected}
    evidence = [(tc, item) for tc in selected for item in evidence_by_tc[tc]]
    for tc, item in evidence:
        mode = "inline text" if item.inline_text else "attachment"
        print(f"{tc}: {item.category}\\{item.path.name} ({mode})")
    if not evidence:
        raise ValueError(f"Tidak ada file evidence pada TC yang dipilih ({', '.join(selected)}). Upload dibatalkan.")
    if dry_run and (not base_url or not token):
        print("Dry run: no Confluence request was made.")
        return 0
    if not base_url or not token:
        raise ValueError("--base-url and --token are required unless --dry-run is used")

    # 1. GET isi halaman Confluence terlebih dahulu
    client = ConfluenceClient(base_url, token, username)
    page = client.get_page(page_id)
    page_tcs = find_page_test_cases(page.storage)
    if page_tcs:
        missing_in_page = [tc for tc in selected if tc not in page_tcs]
        displayed_tcs = page_tcs if select.strip().lower() == "all" else [tc for tc in selected if tc in page_tcs]
        if displayed_tcs:
            print(f"TC yang ditemukan di Confluence page {page.page_id}: {', '.join(displayed_tcs)}")
        if missing_in_page:
            raise ValueError(
                f"TC {', '.join(missing_in_page)} tidak ditemukan di halaman Confluence {page.page_id}. Upload dibatalkan."
            )

    rendered_by_tc = {tc: render_tc_evidence(tc, root, page_id) for tc in selected if evidence_by_tc[tc]}
    tcs_to_update: dict[str, dict[int, str]] = {}
    for tc, rendered in rendered_by_tc.items():
        is_synced, mismatches = check_tc_sync_status(page.storage, rendered, tc_name=tc)
        if is_synced:
            print(f"{tc}: Sudah berisi file dan sudah sesuai dengan path lokal (skip).")
        else:
            print(f"{tc}: Belum sesuai dengan Confluence [{', '.join(mismatches)}] -> akan di-update dan disesuaikan.")
            tcs_to_update[tc] = rendered

    if not tcs_to_update:
        print("Semua TC yang dipilih sudah berisi file dan sudah sesuai. Tidak ada perubahan yang di-upload ke Confluence.")
        return 0

    updated_storage = update_table_rows_by_tc(page.storage, tcs_to_update)

    if preview:
        preview.write_text(updated_storage, encoding="utf-8")
        print(f"Preview written to {preview}")
        return 0
    if dry_run:
        print("Dry run: validasi tabel Confluence berhasil, tidak ada upload yang dilakukan.")
        return 0

    # 2. Upload attachments & update halaman Confluence per batch
    tc_keys = list(tcs_to_update.keys())
    total_tcs = len(tc_keys)
    effective_batch_size = max(1, batch_size)
    batches = [tc_keys[i : i + effective_batch_size] for i in range(0, total_tcs, effective_batch_size)]
    total_batches = len(batches)
    total_uploaded = 0

    if total_batches > 1:
        print(f"\nMemulai proses upload untuk {total_tcs} TC (dibagi dalam {total_batches} batch, {effective_batch_size} TC/batch)...")

    for batch_idx, batch in enumerate(batches, start=1):
        if total_batches > 1:
            batch_label = f"Batch {batch_idx}/{total_batches} ({batch[0]} - {batch[-1]})"
            print(f"\n{'='*25} {batch_label} {'='*25}")
        
        # Ambil state page terbaru agar version & storage selalu sinkron
        current_page = client.get_page(page_id) if batch_idx > 1 else page
        
        batch_tcs_to_render: dict[str, dict[int, str]] = {}
        for tc in batch:
            rendered = tcs_to_update[tc]
            existing_content = _categories_with_existing_content(current_page.storage, rendered, tc_name=tc)
            for item in evidence_by_tc[tc]:
                if not item.inline_text and item.category not in existing_content:
                    try:
                        size = item.path.stat().st_size
                        size_str = f"{size / 1024:.1f} KB" if size < 1024 * 1024 else f"{size / (1024 * 1024):.2f} MB"
                    except OSError:
                        size_str = "unknown size"
                    print(f"  [{tc}] Mengupload attachment: {item.attachment_name} ({size_str})...")
                    uploaded = client.upload_attachment(current_page.page_id, item)
                    if uploaded:
                        total_uploaded += 1
                        print(f"  [{tc}] -> Berhasil upload.")
                    else:
                        print(f"  [{tc}] -> File sudah ada di Confluence dengan ukuran identik (skip upload data).")
                    time.sleep(0.3)
            batch_tcs_to_render[tc] = rendered
        
        # Update halaman Confluence untuk batch ini
        action_desc = f"Menyimpan batch {batch_idx}/{total_batches}" if total_batches > 1 else "Menyimpan perubahan"
        print(f"\n  -> {action_desc} ({len(batch)} TC) ke halaman Confluence (v{current_page.version + 1})...")
        updated_storage = update_table_rows_by_tc(current_page.storage, batch_tcs_to_render)
        client.update_page(current_page, updated_storage)
        print(f"  -> [✓] Berhasil disimpan ke Confluence!")
        
        if batch_idx < total_batches:
            time.sleep(1.0)

    print(f"\nSelesai! Berhasil mengupdate {total_tcs} TC ke Confluence (total {total_uploaded} attachment diupload).")
    return 0


def execute_scenario_upload(
    *,
    scenarios: list[ScenarioData],
    select: str,
    base_url: str | None,
    page_id: str,
    token: str | None,
    username: str | None = None,
    preview: Path | None = None,
    dry_run: bool = False,
    batch_size: int = 10,
) -> int:
    if not scenarios:
        raise ValueError("Tidak ada data scenario TC yang ditemukan dari Excel.")
    available_tcs = [s.tc_name for s in scenarios]
    selected_names = parse_selection(select, available_tcs)
    if not selected_names:
        raise ValueError("Tidak ada TC yang dipilih. Proses dibatalkan.")

    scenario_map = {s.tc_name: s for s in scenarios}
    selected_scenarios = [scenario_map[tc] for tc in selected_names if tc in scenario_map]

    for sc in selected_scenarios:
        func_preview = (sc.function[:35] + "...") if len(sc.function) > 38 else sc.function
        scen_preview = (sc.scenario[:45] + "...") if len(sc.scenario) > 48 else sc.scenario
        print(f"{sc.tc_name}: Function={func_preview!r} | Scenario={scen_preview!r}")

    if dry_run and (not base_url or not token):
        print("Dry run: no Confluence request was made.")
        return 0
    if not base_url or not token:
        raise ValueError("--base-url and --token are required unless --dry-run is used")

    client = ConfluenceClient(base_url, token, username)
    page = client.get_page(page_id)
    page_tcs = find_page_test_cases(page.storage)
    empty_sections_available = count_empty_layout_sections(page.storage)
    print(f"TC yang saat ini ada di Confluence page {page.page_id}: {_format_tc_summary(page_tcs)}")
    if empty_sections_available > 0:
        print(f"Section kosong terdeteksi di Confluence: {empty_sections_available} section kosong siap diisi.")

    scenarios_to_update: list[ScenarioData] = []
    remaining_empty_sections = empty_sections_available
    for sc in selected_scenarios:
        is_synced, mismatches, exists_on_page = check_tc_scenario_sync_status(page.storage, sc)
        if is_synced:
            print(f"{sc.tc_name}: Scenario (Row 1-7) & posisi section sudah sesuai dengan Confluence (skip).")
        elif not exists_on_page:
            if remaining_empty_sections > 0:
                remaining_empty_sections -= 1
                print(
                    f"{sc.tc_name}: Belum ada di Confluence -> akan dibuatkan tabel baru ke dalam section kosong yang tersedia (1 tabel = 1 section)."
                )
            else:
                print(
                    f"{sc.tc_name}: Belum ada di Confluence & tidak ada section kosong -> akan dibuatkan 1 section baru di bawahnya beserta tabel TC."
                )
            scenarios_to_update.append(sc)
        else:
            if not _is_tc_in_own_section(page.storage, sc.tc_name) and remaining_empty_sections > 0:
                remaining_empty_sections -= 1
            print(f"{sc.tc_name}: Scenario belum sesuai [{', '.join(mismatches)}] -> akan di-update (Row 1-7 Kolom 2).")
            scenarios_to_update.append(sc)

    if not scenarios_to_update:
        print("Semua TC yang dipilih sudah sesuai dengan Excel. Tidak ada perubahan yang di-upload ke Confluence.")
        return 0

    if preview:
        updated_storage = update_scenarios_by_tc(page.storage, scenarios_to_update)
        preview.write_text(updated_storage, encoding="utf-8")
        print(f"Preview written to {preview}")
        return 0
    if dry_run:
        print("Dry run: validasi scenario berhasil, tidak ada perubahan yang dikirim ke Confluence.")
        return 0

    total_tcs = len(scenarios_to_update)
    effective_batch_size = max(1, batch_size)
    batches = [scenarios_to_update[i : i + effective_batch_size] for i in range(0, total_tcs, effective_batch_size)]
    total_batches = len(batches)

    if total_batches > 1:
        print(f"\nMemulai proses upload/update scenario untuk {total_tcs} TC ({total_batches} batch, {effective_batch_size} TC/batch)...")

    for batch_idx, batch in enumerate(batches, start=1):
        if total_batches > 1:
            batch_label = f"Batch {batch_idx}/{total_batches} ({batch[0].tc_name} - {batch[-1].tc_name})"
            print(f"\n{'='*25} {batch_label} {'='*25}")

        current_page = client.get_page(page_id) if batch_idx > 1 else page
        action_desc = f"Menyimpan scenario batch {batch_idx}/{total_batches}" if total_batches > 1 else "Menyimpan perubahan scenario"
        print(f"  -> {action_desc} ({len(batch)} TC) ke halaman Confluence (v{current_page.version + 1})...")
        updated_storage = update_scenarios_by_tc(current_page.storage, batch)
        client.update_page(current_page, updated_storage)
        print("  -> [✓] Berhasil disimpan ke Confluence!")

        if batch_idx < total_batches:
            time.sleep(1.0)

    print(f"\nSelesai! Berhasil mengupdate scenario (Row 1-7 Kolom 2) untuk {total_tcs} TC di Confluence.")
    return 0


def _prompt_value(label: str, default: str | None = None, show_default: bool = False) -> str:
    while True:
        suffix = f" [{default}]" if (default and show_default) else ""
        value = input(f"{label}{suffix}: ").strip().strip("\"'")
        if value:
            return value
        if default:
            return default
        print(f"  [!] {label} wajib diisi.")


def _prompt_root_path(default_root: Path | None = None) -> Path:
    fallback = str(default_root) if default_root else None
    while True:
        raw_path = _prompt_value("Masukkan Path Evidence", fallback, show_default=bool(fallback))
        candidate = Path(raw_path)
        if not candidate.is_dir():
            print(f"  [!] Folder tidak ditemukan: {candidate}")
            continue
        tc_dirs = [p for p in candidate.iterdir() if p.is_dir() and re.fullmatch(r"TC\d+", p.name, re.IGNORECASE)]
        if not tc_dirs:
            print(f"  [!] Tidak ada folder TCxxx di dalam: {candidate}")
            continue
        return candidate


def _prompt_excel_path(default_excel: Path | None = None) -> tuple[Path, list[str]]:
    fallback = str(default_excel) if default_excel else None
    while True:
        raw_path = _prompt_value(
            "Masukkan Path Folder atau File Excel (.xlsx)",
            fallback,
            show_default=bool(fallback),
        )
        candidate = Path(raw_path)

        # Jika user memasukkan path folder (misal: C:\Users\entru\OneDrive\Documents),
        # otomatis cari file .xlsx di dalam folder tersebut
        if candidate.is_dir():
            xlsx_files = sorted(
                (
                    p
                    for p in candidate.iterdir()
                    if p.is_file()
                    and p.suffix.casefold() == ".xlsx"
                    and not p.name.startswith("~$")
                ),
                key=lambda p: natural_sort_key(p.name),
            )
            if not xlsx_files:
                print(f"  [!] Tidak ada file .xlsx yang ditemukan di dalam folder: {candidate}")
                continue
            if len(xlsx_files) == 1:
                candidate = xlsx_files[0]
                print(f"  [✓] File Excel terdeteksi otomatis: {candidate.name}")
            else:
                print(f"\nDaftar File Excel (.xlsx) di folder {candidate}:")
                for idx, f_path in enumerate(xlsx_files, start=1):
                    print(f"  {idx}. {f_path.name}")
                while True:
                    f_choice = _prompt_value("Pilih Nomor atau Nama File Excel", "1", show_default=True)
                    if f_choice.isdigit():
                        num = int(f_choice)
                        if 1 <= num <= len(xlsx_files):
                            candidate = xlsx_files[num - 1]
                            break
                        print(f"  [!] Nomor harus antara 1 sampai {len(xlsx_files)}.")
                        continue
                    matched_file = next(
                        (
                            f
                            for f in xlsx_files
                            if f.name.casefold() == f_choice.casefold()
                            or f.stem.casefold() == f_choice.casefold()
                        ),
                        None,
                    )
                    if matched_file:
                        candidate = matched_file
                        break
                    print(f"  [!] File {f_choice!r} tidak ditemukan di daftar.")
        elif not candidate.is_file() and candidate.with_suffix(".xlsx").is_file():
            candidate = candidate.with_suffix(".xlsx")

        if not candidate.is_file():
            print(f"  [!] File atau folder Excel tidak ditemukan: {candidate}")
            continue
        try:
            sheets = list_excel_sheets(candidate)
            return candidate, sheets
        except (ValueError, OSError) as err:
            fallback = str(candidate)
            print(f"  [!] {err}")


def _prompt_spreadsheet_source(default_url: str | None = None) -> tuple[str, bytes, list[str]]:
    print("\n  [i] Tips: Pastikan akses Share di Google Spreadsheet sudah diatur ke")
    print("      'Anyone with the link' (Siapa saja yang memiliki link -> Viewer).")
    fallback = default_url if default_url else None
    while True:
        raw_url = _prompt_value(
            "Masukkan Link URL Google Spreadsheet (atau Spreadsheet ID)",
            fallback,
            show_default=bool(fallback),
        )
        try:
            print("  -> Mengunduh data dari Google Spreadsheet...")
            xlsx_bytes = fetch_spreadsheet_xlsx_bytes(raw_url)
            sheets = list_excel_sheets(xlsx_bytes)
            print(f"  [✓] Berhasil terhubung ke Spreadsheet ({len(sheets)} sheet terdeteksi).")
            return raw_url, xlsx_bytes, sheets
        except (ValueError, OSError) as err:
            fallback = raw_url
            print(f"  [!] {err}")


def _prompt_sheet_selection(sheets: list[str], default_sheet: str | None = None) -> str:
    print("\nDaftar Sheet yang tersedia:")
    for idx, name in enumerate(sheets, start=1):
        print(f"  {idx}. {name}")
    fallback = default_sheet if (default_sheet and default_sheet in sheets) else sheets[0]
    while True:
        choice = _prompt_value("Pilih Nama Sheet atau Nomor Urut", fallback, show_default=True)
        if choice.isdigit():
            num = int(choice)
            if 1 <= num <= len(sheets):
                return sheets[num - 1]
            print(f"  [!] Nomor sheet harus antara 1 sampai {len(sheets)}.")
            continue
        for s in sheets:
            if s == choice or s.casefold() == choice.casefold():
                return s
        print(f"  [!] Sheet {choice!r} tidak ditemukan. Pilih nomor 1-{len(sheets)} atau ketik nama sheet.")


def _print_sheet_preview(cells: dict[tuple[str, int], str], max_row: int) -> None:
    """Display a brief preview of the first few non-empty rows and columns in the selected sheet."""
    if not cells:
        print("  [!] Sheet ini tampak kosong.")
        return
    cols_present = sorted({col for (col, _) in cells}, key=_col_letter_to_index)
    rows_present = sorted({r for (_, r) in cells})
    preview_rows = rows_present[:3]
    print(f"\nInfo Sheet: Terdeteksi data hingga baris ke-{max_row} (Kolom: {', '.join(cols_present[:12])})")
    print("Preview baris awal di Excel:")
    for r in preview_rows:
        row_items: list[str] = []
        for c in cols_present[:10]:
            val = cells.get((c, r), "").replace("\r\n", " ").replace("\n", " ").strip()
            if val:
                short_val = (val[:22] + "..") if len(val) > 24 else val
                row_items.append(f"{c}{r}={short_val!r}")
        if row_items:
            print(f"  Row {r}: " + " | ".join(row_items))


def _prompt_excel_field_specs(
    cells: dict[tuple[str, int], str],
    max_row: int,
    previous_specs: dict[str, str] | None = None,
) -> tuple[list[ScenarioData], dict[str, str]]:
    prev = previous_specs or {}
    _print_sheet_preview(cells, max_row)

    print("\n" + "-" * 60)
    print("Pengaturan Kolom & Row Excel untuk Tabel Confluence (Row 1 - Row 7):")
    print("Petunjuk format input:")
    print("  * Range Kolom & Row : contoh A2-A97 atau B2:B97 (ambil dari kolom & row berapa sampai berapa)")
    print("  * Satu Cell tetap   : contoh B2 (jika 1 cell dipakai sama untuk semua TC, misal Function di B2)")
    print("  * Huruf Kolom saja  : contoh C (otomatis mengikuti rentang row dari No. Test Case)")
    print("  * Ketik '-'         : jika ingin melewati/mengosongkan field tersebut")
    print("-" * 60)

    while True:
        specs: dict[str, str] = {}
        # 1. No. Test Case (Row 1 Col 2)
        default_tc_spec = prev.get("tc_number", f"A2-A{max_row}" if max_row >= 2 else "A2")
        while True:
            tc_input = _prompt_value(
                "1. [Row 1 Kolom 2] No. Test Case (contoh: A2-A97)",
                default_tc_spec,
                show_default=True,
            )
            try:
                _, default_start, default_end = parse_excel_column_row_spec(tc_input)
                specs["tc_number"] = tc_input
                break
            except ValueError as err:
                print(f"  [!] {err}")

        field_prompts = [
            ("function", "2. [Row 2 Kolom 2] Function        (contoh: B2-B97, B2, atau B)"),
            ("scenario", "3. [Row 3 Kolom 2] Scenario        (contoh: C2-C97 atau C)"),
            ("pre_condition", "4. [Row 4 Kolom 2] Pre Condition   (contoh: D2-D97 atau D)"),
            ("input_data", "5. [Row 5 Kolom 2] Input Data      (contoh: E2-E97 atau E)"),
            ("steps", "6. [Row 6 Kolom 2] Steps           (contoh: F2-F97 atau F)"),
            ("expected_result", "7. [Row 7 Kolom 2] Expected Result (contoh: G2-G97 atau G)"),
        ]

        for key, label in field_prompts:
            prev_val = prev.get(key)
            while True:
                raw_val = _prompt_value(label, prev_val, show_default=bool(prev_val))
                if raw_val.strip().lower() in {"-", "skip", "none", "kosong"}:
                    specs[key] = "-"
                    break
                try:
                    parse_excel_column_row_spec(raw_val, default_start, default_end)
                    specs[key] = raw_val
                    break
                except ValueError as err:
                    print(f"  [!] {err}")

        try:
            scenarios = extract_scenarios_from_excel(cells, specs, default_start, default_end)
            if not scenarios:
                print(
                    f"  [!] Tidak ada Nomor TC (seperti TC001 atau angka) yang ditemukan pada range {specs['tc_number']!r}. "
                    "Silakan periksa kembali kolom & row Excel Anda.\n"
                )
                continue
            return scenarios, specs
        except ValueError as err:
            print(f"  [!] {err}\n")


def _format_tc_summary(tc_list: list[str]) -> str:
    if not tc_list:
        return "Tidak ada TC yang terdeteksi"
    if len(tc_list) > 5:
        return f"{tc_list[0]} - {tc_list[-1]} ({len(tc_list)} TC)"
    return f"{', '.join(tc_list)} ({len(tc_list)} TC)"


def _run_scenario_menu(
    args: argparse.Namespace,
    base_url: str,
    page_id: str,
    token: str,
    state: dict[str, object],
) -> str:
    """Run the Scenario Upload/Update submenu. Returns 'menu' to go back to main menu, 'home' for credentials, or 'exit'."""
    excel_path = state.get("excel_path")
    spreadsheet_url = state.get("spreadsheet_url")
    sheet_name = state.get("sheet_name")
    field_specs = state.get("field_specs")

    while True:
        print("\nPilih Sumber Data Scenario:")
        print("  1. Dari File Excel Lokal (.xlsx)")
        print("  2. Dari Google Spreadsheet (Link URL / Spreadsheet ID)")
        print("  3. Kembali ke Menu Utama")
        try:
            src_choice = input("Pilih sumber data (1-3): ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return "exit"

        if src_choice in {"3", "menu", "back", "kembali"}:
            return "menu"
        if src_choice in {"exit", "quit", "q", "keluar"}:
            return "exit"
        if src_choice == "home":
            return "home"
        if src_choice not in {"1", "2", "lokal", "excel", "spreadsheet", "gsheet"}:
            print("  [!] Pilihan tidak valid. Silakan ketik 1, 2, atau 3.")
            continue

        is_spreadsheet = src_choice in {"2", "spreadsheet", "gsheet"}
        xlsx_source: Path | bytes
        source_label: str

        if is_spreadsheet:
            url_str, xlsx_bytes, sheets = _prompt_spreadsheet_source(
                spreadsheet_url if isinstance(spreadsheet_url, str) else None
            )
            spreadsheet_url = url_str
            state["spreadsheet_url"] = url_str
            xlsx_source = xlsx_bytes
            source_label = "Google Spreadsheet"
        else:
            xlsx_file, sheets = _prompt_excel_path(excel_path if isinstance(excel_path, Path) else None)
            excel_path = xlsx_file
            state["excel_path"] = xlsx_file
            xlsx_source = xlsx_file
            source_label = f"Excel ({xlsx_file.name})"

        selected_sheet = _prompt_sheet_selection(sheets, sheet_name if isinstance(sheet_name, str) else None)
        try:
            cells, max_row = read_excel_sheet_cells(xlsx_source, selected_sheet)
        except Exception as err:
            print(f"  [!] Gagal membaca sheet {selected_sheet!r}: {err}")
            continue

        scenarios, specs = _prompt_excel_field_specs(
            cells,
            max_row,
            field_specs if isinstance(field_specs, dict) else None,
        )

        sheet_name = selected_sheet
        field_specs = specs
        state["sheet_name"] = selected_sheet
        state["field_specs"] = specs

        excel_tc_names = [s.tc_name for s in scenarios]
        confluence_tcs: list[str] = []
        try:
            client = ConfluenceClient(base_url, token, args.username)
            page = client.get_page(page_id)
            confluence_tcs = find_page_test_cases(page.storage)
        except Exception as error:
            print(f"  [!] Peringatan: Gagal membaca Confluence page {page_id}: {error}")

        print(f"\nTC dari {source_label} [{selected_sheet}]: {_format_tc_summary(excel_tc_names)}")
        print(f"TC di Confluence                        : {_format_tc_summary(confluence_tcs)}")
        print("\nFormat select (Upload / Update Scenario):")
        print("TC001       -> untuk upload/update scenario 1 TC")
        print("TC001,TC005 -> untuk upload/update beberapa TC tertentu")
        print("TC001-TC005 -> untuk upload/update TC dalam range")
        print("all         -> untuk upload/update semua TC")
        print("setting     -> untuk ubah Sumber Data (Excel/Spreadsheet) / Sheet / Kolom & Row")
        print("menu        -> untuk kembali ke Menu Utama (Scenario / Evidence)")
        print("home        -> untuk kembali ke setup Page ID & Token")
        print("exit        -> untuk keluar")
        print("-" * 60)

        while True:
            try:
                select_input = input("\nSelect TC (Scenario): ").strip()
            except (EOFError, KeyboardInterrupt):
                return "exit"
            cmd = select_input.lower()
            if cmd in {"exit", "quit", "q", "keluar"}:
                return "exit"
            if cmd == "home":
                return "home"
            if cmd in {"menu", "back", "kembali"}:
                return "menu"
            if cmd in {"setting", "config", "excel", "spreadsheet"}:
                print("\nMengubah pengaturan Sumber Data, Sheet, dan Kolom/Row...\n" + "-" * 60)
                break
            if not select_input:
                print("  [!] Silakan pilih TC terlebih dahulu (contoh: TC001, TC001-TC005, atau all).")
                continue
            print()
            try:
                # Re-read source so any live edits saved by user in Excel or Google Spreadsheet are picked up immediately
                if is_spreadsheet and isinstance(spreadsheet_url, str):
                    fresh_source: Path | bytes = fetch_spreadsheet_xlsx_bytes(spreadsheet_url)
                else:
                    fresh_source = xlsx_source
                fresh_cells, _ = read_excel_sheet_cells(fresh_source, selected_sheet)
                _, def_start, def_end = parse_excel_column_row_spec(specs["tc_number"])
                fresh_scenarios = extract_scenarios_from_excel(fresh_cells, specs, def_start, def_end)
                execute_scenario_upload(
                    scenarios=fresh_scenarios,
                    select=select_input,
                    base_url=base_url,
                    page_id=page_id,
                    token=token,
                    username=args.username,
                    preview=args.preview,
                    dry_run=args.dry_run,
                    batch_size=getattr(args, "batch_size", 5),
                )
            except (ConfluenceError, OSError, ValueError, KeyError) as error:
                print(f"Error: {error}", file=sys.stderr)


def _run_evidence_menu(
    args: argparse.Namespace,
    base_url: str,
    page_id: str,
    token: str,
    state: dict[str, object],
) -> str:
    """Run the Evidence Upload submenu. Returns 'menu' to go back to main menu, 'home' for credentials, or 'exit'."""
    current_root = state.get("root") or args.root

    while True:
        root = _prompt_root_path(current_root if isinstance(current_root, Path) else None)
        state["root"] = root
        current_root = root

        local_tc_names = sorted(
            (p.name.upper() for p in root.iterdir() if p.is_dir() and re.fullmatch(r"TC\d+", p.name, re.IGNORECASE)),
            key=tc_sort_key,
        )

        confluence_tcs: list[str] = []
        try:
            client = ConfluenceClient(base_url, token, args.username)
            page = client.get_page(page_id)
            confluence_tcs = find_page_test_cases(page.storage)
        except Exception as error:
            print(f"  [!] Peringatan: Gagal membaca Confluence page {page_id}: {error}")

        print(f"\nFolder TC terdeteksi: {_format_tc_summary(local_tc_names)}")
        print(f"TC Conflue terdeteksi: {_format_tc_summary(confluence_tcs)}")
        print("\nFormat select (Upload Evidence):")
        print("TC001       -> untuk upload 1 TC")
        print("TC001,TC005 -> untuk upload beberapa TC tertentu")
        print("TC001-TC003 -> untuk upload TC dalam range")
        print("all         -> untuk upload semua TC")
        print("path        -> untuk ubah Path Folder Evidence")
        print("menu        -> untuk kembali ke Menu Utama (Scenario / Evidence)")
        print("home        -> untuk kembali ke setup Page ID & Token")
        print("exit        -> untuk keluar")
        print("-" * 60)

        while True:
            try:
                select_input = input("\nSelect TC (Evidence): ").strip()
            except (EOFError, KeyboardInterrupt):
                return "exit"
            cmd = select_input.lower()
            if cmd in {"exit", "quit", "q", "keluar"}:
                return "exit"
            if cmd == "home":
                return "home"
            if cmd in {"menu", "back", "kembali"}:
                return "menu"
            if cmd == "path":
                current_root = None
                break
            if not select_input:
                print("  [!] Silakan pilih TC terlebih dahulu (contoh: TC001 atau TC001-TC003).")
                continue
            print()
            try:
                execute_upload(
                    root=root,
                    select=select_input,
                    base_url=base_url,
                    page_id=page_id,
                    token=token,
                    username=args.username,
                    preview=args.preview,
                    dry_run=args.dry_run,
                    batch_size=getattr(args, "batch_size", 5),
                )
            except (ConfluenceError, OSError, ValueError, KeyError) as error:
                print(f"Error: {error}", file=sys.stderr)


def run_interactive_cli(args: argparse.Namespace) -> int:
    if os.name == "nt":
        os.system("title Automation Upload Scenario dan Evidence v3")
    else:
        sys.stdout.write("\033]0;Automation Upload Scenario dan Evidence v3\007")
        sys.stdout.flush()

    print("=" * 60)
    print("          Automation Upload Scenario & Evidence v3          ")
    print("=" * 60)
    print("Selamat datang di aplikasi Automation Upload Scenario & Evidence v3!\n")

    current_page_id = args.page_id
    current_token = args.token
    base_url = args.base_url or DEFAULT_BASE_URL
    session_state: dict[str, object] = {"root": args.root}

    while True:
        page_id = _prompt_value("Masukkan Page ID", current_page_id, show_default=bool(current_page_id))
        token = _prompt_value("Masukkan Personal Token", current_token, show_default=False)

        current_page_id = page_id
        current_token = token

        # Verifikasi ringkas koneksi ke Confluence page
        try:
            client = ConfluenceClient(base_url, token, args.username)
            page = client.get_page(page_id)
            confluence_tcs = find_page_test_cases(page.storage)
            print(f"\n  [✓] Terhubung ke Confluence: {page.title!r} (Page ID: {page.page_id}, Versi: v{page.version})")
            print(f"  [i] TC di Confluence saat ini: {_format_tc_summary(confluence_tcs)}")
        except Exception as error:
            print(f"\n  [!] Peringatan: Gagal membaca Confluence page {page_id}: {error}")

        while True:
            print("\n" + "=" * 60)
            print("                         MENU UTAMA                         ")
            print("=" * 60)
            print("  1. Upload / Update Scenario (dari Excel Lokal / Google Spreadsheet -> Row 1-7)")
            print("  2. Upload Evidence (dari Folder Lokal -> Row 9 & Row 10)")
            print("  3. Ubah Kredensial (Page ID / Personal Token)")
            print("  4. Keluar (Exit)")
            print("=" * 60)

            try:
                menu_choice = input("Pilih menu (1-4): ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print("\nTerima kasih telah menggunakan Automation Upload Evidence v3.")
                return 0

            if menu_choice in {"4", "exit", "quit", "q", "keluar"}:
                print("Terima kasih telah menggunakan Automation Upload Evidence v3.")
                return 0
            if menu_choice in {"3", "home", "kredensial", "token"}:
                print("\nKembali ke pengaturan Page ID dan Personal Token...\n" + "-" * 60)
                break
            if menu_choice in {"1", "scenario", "excel", "spreadsheet"}:
                print("\n--- [Menu 1: Upload / Update Scenario (Excel Lokal / Google Spreadsheet)] ---")
                nav = _run_scenario_menu(args, base_url, page_id, token, session_state)
                if nav == "exit":
                    print("Terima kasih telah menggunakan Automation Upload Evidence v3.")
                    return 0
                if nav == "home":
                    print("\nKembali ke pengaturan Page ID dan Personal Token...\n" + "-" * 60)
                    break
            elif menu_choice in {"2", "evidence", "folder"}:
                print("\n--- [Menu 2: Upload Evidence dari Folder Lokal] ---")
                nav = _run_evidence_menu(args, base_url, page_id, token, session_state)
                if nav == "exit":
                    print("Terima kasih telah menggunakan Automation Upload Evidence v3.")
                    return 0
                if nav == "home":
                    print("\nKembali ke pengaturan Page ID dan Personal Token...\n" + "-" * 60)
                    break
            else:
                print("  [!] Pilihan tidak valid. Silakan masukkan angka 1, 2, 3, atau 4.")


def main() -> int:
    args = build_parser().parse_args()
    if not args.select:
        return run_interactive_cli(args)
    if not args.root:
        raise ValueError("Path root evidence belum diatur. Gunakan --root atau set $env:PATH_ROOT_EVIDENCE")
    if not args.page_id:
        raise ValueError("Page ID belum diatur. Gunakan --page-id atau set $env:CONFLUENCE_PAGE_ID")
    return execute_upload(
        root=args.root,
        select=args.select,
        base_url=args.base_url,
        page_id=args.page_id,
        token=args.token,
        username=args.username,
        preview=args.preview,
        dry_run=args.dry_run,
        batch_size=args.batch_size,
    )


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ConfluenceError, OSError, ValueError, KeyError) as error:
        print(f"Error: {error}", file=sys.stderr)
        raise SystemExit(1)
