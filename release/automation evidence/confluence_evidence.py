"""Upload local test evidence and render it into Confluence table rows."""

from __future__ import annotations

import argparse
import html
import json
import mimetypes
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


SCREEN_FOLDERS = {"screen capture", "screen capture android", "screen capture ios"}
ROW_FOLDERS = {9: SCREEN_FOLDERS, 10: {"database", "kafka", "log"}}
ROOT_FILE_HINTS = {"database": "Database", "db": "Database", "kafka": "Kafka", "log": "Log"}
INLINE_TEXT_CATEGORIES = {"log", "kafka"}
INLINE_TEXT_EXTENSIONS = {".txt", ".log", ".json", ".csv"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
CANONICAL_CATEGORIES = {
    "screen capture": "Screen Capture",
    "screen capture android": "Screen Capture Android",
    "screen capture ios": "Screen Capture iOS",
    "database": "Database",
    "kafka": "Kafka",
    "log": "Log",
}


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
    def __init__(self, base_url: str, token: str, username: str | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.username = username or os.getenv("CONFLUENCE_USERNAME")

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        content_type: str = "application/json",
        headers: dict[str, str] | None = None,
    ) -> tuple[int, bytes]:
        request = urllib.request.Request(
            self.base_url + path,
            data=body,
            method=method,
            headers={"Accept": "application/json", "Content-Type": content_type, **(headers or {})},
        )
        if self.username or ":" in self.token:
            import base64

            credentials = self.token if ":" in self.token else f"{self.username}:{self.token}"
            request.add_header("Authorization", "Basic " + base64.b64encode(credentials.encode()).decode())
        else:
            request.add_header("Authorization", "Bearer " + self.token)
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            raise ConfluenceError(f"{method} {path} failed ({error.code}): {detail[:500]}") from error
        except urllib.error.URLError as error:
            raise ConfluenceError(f"{method} {path} failed: {error.reason}") from error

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

    def upload_attachment(self, page_id: str, evidence: EvidenceFile) -> None:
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
        except ConfluenceError as error:
            error_text = str(error)
            if "409" not in error_text and "same file name as an existing attachment" not in error_text:
                raise
            query = urllib.parse.urlencode({"filename": filename, "expand": "results.id"})
            _, payload = self._request("GET", f"/rest/api/content/{page_id}/child/attachment?{query}")
            attachments = json.loads(payload).get("results", [])
            if not attachments:
                raise ConfluenceError(f"Attachment {filename!r} already exists but could not be located") from error
            self._request(
                "POST",
                f"/rest/api/content/{page_id}/child/attachment/{attachments[0]['id']}/data",
                body=multipart,
                content_type=f"multipart/form-data; boundary={boundary.decode()}",
                headers={"X-Atlassian-Token": "no-check"},
            )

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
    if category.casefold() in INLINE_TEXT_CATEGORIES:
        return path.suffix.casefold() in INLINE_TEXT_EXTENSIONS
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


def _sanitize_xml_chars(text: str) -> str:
    """Remove control characters that are invalid in XML 1.0 (such as char 0-8, 11-12, 14-31)."""
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x84\x86-\x9f]", "", text)


def _evidence_markup(page_id: str, item: EvidenceFile) -> str:
    if item.inline_text:
        content = item.path.read_text(encoding="utf-8", errors="replace").strip("\r\n")
        content = _sanitize_xml_chars(content)
        content = html.escape(content)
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
        for row, folders in ROW_FOLDERS.items():
            if item.category.casefold() in folders:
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
            for row, folders in ROW_FOLDERS.items():
                if item.category.casefold() in folders:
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
    if category_key in INLINE_TEXT_CATEGORIES:
        if _extract_expand_attachments(existing_markup):
            return False
        existing_text = _normalize_inline_text(existing_markup)
        desired_text = _normalize_inline_text(desired_markup)
        return bool(desired_text) and existing_text == desired_text

    if not _images_have_expected_height(existing_markup):
        return False
    return _expand_attachments_match(existing_markup, desired_markup, tc_name=tc_name)


def _strip_tags(value: str) -> str:
    without_macros = EXPAND_RE.sub("", value)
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
    desired_by_key = {title.casefold(): (title, markup) for markup in EXPAND_RE.findall(desired) if (title := _expand_title(markup))}
    existing_by_key = {title.casefold(): (title, markup) for markup in EXPAND_RE.findall(cell_text) if (title := _expand_title(markup))}
    matched_keys = set(existing_by_key) & set(desired_by_key)
    missing_keys = set(desired_by_key) - matched_keys

    def replace_expand(match: re.Match[str]) -> str:
        title = _expand_title(match.group(0))
        if not title:
            return ""
        key = title.casefold()
        if key not in desired_by_key:
            return ""
        if _expand_matches_desired(match.group(0), desired_by_key[key][1], key, tc_name=tc_name):
            return match.group(0)
        return desired_by_key[key][1]

    reconciled = EXPAND_RE.sub(replace_expand, cell_text)
    if missing_keys:
        insertion = "".join(desired_by_key[key][1] for key in sorted(missing_keys, key=lambda k: natural_sort_key(desired_by_key[k][0])))
        closing_start = reconciled.lower().rfind("</")
        reconciled = reconciled[:closing_start] + insertion + reconciled[closing_start:]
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
        desired_by_key = {title.casefold(): (title, markup) for markup in EXPAND_RE.findall(desired) if (title := _expand_title(markup))}
        existing_by_key = {title.casefold(): (title, markup) for markup in EXPAND_RE.findall(cell_text) if (title := _expand_title(markup))}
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
        desired_by_key = {title.casefold(): (title, markup) for markup in EXPAND_RE.findall(desired) if (title := _expand_title(markup))}
        for markup in EXPAND_RE.findall(cell_text):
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

    # 2. POST attachment & PUT update halaman Confluence hanya untuk TC yang belum sesuai
    uploaded_count = 0
    for tc, rendered in tcs_to_update.items():
        existing_content = _categories_with_existing_content(page.storage, rendered, tc_name=tc)
        for item in evidence_by_tc[tc]:
            if not item.inline_text and item.category not in existing_content:
                client.upload_attachment(page.page_id, item)
                uploaded_count += 1
    client.update_page(page, updated_storage)
    print(f"Uploaded {uploaded_count} attachment(s) and updated page {page.page_id} for {', '.join(tcs_to_update)}.")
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
        raw_path = _prompt_value("Masukkan Path Evidence", fallback, show_default=False)
        candidate = Path(raw_path)
        if not candidate.is_dir():
            print(f"  [!] Folder tidak ditemukan: {candidate}")
            continue
        tc_dirs = [p for p in candidate.iterdir() if p.is_dir() and re.fullmatch(r"TC\d+", p.name, re.IGNORECASE)]
        if not tc_dirs:
            print(f"  [!] Tidak ada folder TCxxx di dalam: {candidate}")
            continue
        return candidate


def _format_tc_summary(tc_list: list[str]) -> str:
    if not tc_list:
        return "Tidak ada TC yang terdeteksi"
    if len(tc_list) > 5:
        return f"{tc_list[0]} - {tc_list[-1]} ({len(tc_list)} TC)"
    return f"{', '.join(tc_list)} ({len(tc_list)} TC)"


def run_interactive_cli(args: argparse.Namespace) -> int:
    if os.name == "nt":
        os.system("title Automation Upload Evidence")
    else:
        sys.stdout.write("\033]0;Automation Upload Evidence\007")
        sys.stdout.flush()

    print("=" * 60)
    print("                 Automation Upload Evidence                 ")
    print("=" * 60)
    print("Selamat datang di aplikasi Automation Upload Evidence!\n")

    current_page_id = args.page_id
    current_token = args.token
    current_root = args.root
    base_url = args.base_url or DEFAULT_BASE_URL

    while True:
        page_id = _prompt_value("Masukkan Page ID", current_page_id, show_default=False)
        token = _prompt_value("Masukkan Personal Token", current_token, show_default=False)
        root = _prompt_root_path(current_root)

        current_page_id = page_id
        current_token = token
        current_root = root

        # Ambil daftar TC lokal
        local_tc_names = sorted(
            (p.name.upper() for p in root.iterdir() if p.is_dir() and re.fullmatch(r"TC\d+", p.name, re.IGNORECASE)),
            key=tc_sort_key,
        )

        # Ambil daftar TC dari Confluence
        confluence_tcs: list[str] = []
        try:
            client = ConfluenceClient(base_url, token, args.username)
            page = client.get_page(page_id)
            confluence_tcs = find_page_test_cases(page.storage)
        except Exception as error:
            print(f"  [!] Peringatan: Gagal membaca Confluence page {page_id}: {error}")

        print(f"\nFolder TC terdeteksi: {_format_tc_summary(local_tc_names)}")
        print(f"TC Conflue terdeteksi: {_format_tc_summary(confluence_tcs)}")
        print("\nFormat select:")
        print("TC001 = untuk upload 1 TC")
        print("TC001,TC005 -> untuk upload beberapa TC tertentu")
        print("TC001-TC003 -> untuk upload TC dalam range")
        print("all -> untuk upload semua TC")
        print("home -> untuk kembali ke halaman setup awal")
        print("exit -> untuk keluar")
        print("-" * 60)

        should_return_home = False
        while not should_return_home:
            try:
                select_input = input("\nSelect TC: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nTerima kasih telah menggunakan Automation Upload Evidence.")
                return 0
            if select_input.lower() in {"exit", "quit", "q", "keluar"}:
                print("Terima kasih telah menggunakan Automation Upload Evidence.")
                return 0
            if select_input.lower() == "home":
                print("\nKembali ke setup token, page, dan root path...\n" + "-" * 60)
                should_return_home = True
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
                )
            except (ConfluenceError, OSError, ValueError, KeyError) as error:
                print(f"Error: {error}", file=sys.stderr)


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
    )


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ConfluenceError, OSError, ValueError, KeyError) as error:
        print(f"Error: {error}", file=sys.stderr)
        raise SystemExit(1)
