import argparse
import json
import os
import re
import subprocess
from datetime import date, datetime, timezone
from typing import Any

import yaml

from okfgraph.core.config import load_config
from okfgraph.core.security import SecurityError, check_zip_archive_safety


_FILENAME_DATE_RE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})[-_]?([01]\d)[-_]?([0-3]\d)(?!\d)"
)


def _to_iso_utc(val: Any) -> str | None:
    """Normalize datetime, date, or ISO-like string to an ISO-8601 string."""
    if val is None:
        return None
    if isinstance(val, datetime):
        dt = val if val.tzinfo else val.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(val, date):
        return val.strftime("%Y-%m-%d")
    s = str(val).strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        pass
    m = re.match(r"^((?:19|20)\d{2})-([01]\d)-([0-3]\d)$", s)
    if m:
        return s
    return None


def _extract_date_from_filename(filename: str) -> str | None:
    """Extract a plausible YYYY-MM-DD date from a filename like '2026-03-15_Spec.docx'."""
    for match in _FILENAME_DATE_RE.finditer(filename):
        y, m, d = int(match.group(1)), int(match.group(2)), int(match.group(3))
        if 1990 <= y <= 2099 and 1 <= m <= 12 and 1 <= d <= 31:
            try:
                return date(y, m, d).strftime("%Y-%m-%d")
            except ValueError:
                continue
    return None


def _extract_git_commit_date(file_path: str) -> str | None:
    """Return the last git commit ISO timestamp for `file_path`, or None if untracked/unavailable."""
    try:
        abs_p = os.path.abspath(file_path)
        res = subprocess.run(
            ["git", "log", "-1", "--format=%cI", "--", os.path.basename(abs_p)],
            cwd=os.path.dirname(abs_p),
            capture_output=True,
            text=True,
            timeout=2,
        )
        if res.returncode == 0 and res.stdout.strip():
            return _to_iso_utc(res.stdout.strip())
    except Exception:
        pass
    return None


def _extract_md_frontmatter_meta(text: str) -> dict[str, Any]:
    """Parse YAML frontmatter from Markdown text if present."""
    if not text or not text.lstrip().startswith("---"):
        return {}
    m = re.match(r"^\s*---\s*\n(.*?)\n---\s*(?:\n|$)", text, re.DOTALL)
    if not m:
        return {}
    try:
        parsed = yaml.safe_load(m.group(1))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _extract_docx_core_properties(doc) -> dict[str, Any]:
    props = getattr(doc, "core_properties", None)
    if props is None:
        return {}
    return {
        "created_at": _to_iso_utc(getattr(props, "created", None)),
        "modified_at": _to_iso_utc(getattr(props, "modified", None)),
        "author": getattr(props, "last_modified_by", None) or getattr(props, "author", None) or None,
        "revision": str(getattr(props, "revision", "")) or None,
    }


def _extract_pptx_core_properties(prs) -> dict[str, Any]:
    props = getattr(prs, "core_properties", None)
    if props is None:
        return {}
    return {
        "created_at": _to_iso_utc(getattr(props, "created", None)),
        "modified_at": _to_iso_utc(getattr(props, "modified", None)),
        "author": getattr(props, "last_modified_by", None) or getattr(props, "author", None) or None,
        "revision": str(getattr(props, "revision", "")) or None,
    }


def extract_document_metadata(
    file_path: str,
    *,
    embedded_meta: dict[str, Any] | None = None,
    raw_text: str | None = None,
) -> dict[str, Any]:
    """
    Extract temporal and provenance metadata for a source document using a priority cascade:
    1. Embedded document properties (docx/pptx core_properties, markdown YAML frontmatter)
    2. Filename date pattern (e.g. 2026-03-15_Spec.docx)
    3. Git last commit date (if tracked)
    4. Filesystem mtime fallback
    """
    filename = os.path.basename(file_path)
    ext = os.path.splitext(filename)[1].lower()
    emb = dict(embedded_meta or {})

    # 0. Check for remote document sync sidecar (<stem>.remote_meta.json) alongside source file
    stem_for_remote = os.path.splitext(filename)[0]
    remote_sidecar = os.path.join(os.path.dirname(os.path.abspath(file_path)), f"{stem_for_remote}.remote_meta.json")
    remote_meta: dict[str, Any] = {}
    if os.path.exists(remote_sidecar):
        try:
            with open(remote_sidecar, "r", encoding="utf-8") as rf:
                loaded_rm = json.load(rf)
                if isinstance(loaded_rm, dict):
                    remote_meta = loaded_rm
        except Exception:
            remote_meta = {}

    created_at: str | None = emb.get("created_at") or _to_iso_utc(remote_meta.get("created_at"))
    modified_at: str | None = emb.get("modified_at") or _to_iso_utc(remote_meta.get("modified_at"))
    author: str | None = emb.get("author") or remote_meta.get("author")
    revision: str | None = emb.get("revision") or remote_meta.get("etag")
    remote_url: str | None = remote_meta.get("web_url")

    document_date: str | None = None
    date_source: str | None = None

    # 0b. Prefer remote provider modified_at when synced from a remote connector
    if remote_meta.get("modified_at"):
        rm_mod = _to_iso_utc(remote_meta.get("modified_at"))
        if rm_mod:
            modified_at = rm_mod
            document_date = rm_mod
            date_source = f"{remote_meta.get('remote_system', 'remote')}.modified_at"

    # 1a. Markdown frontmatter
    if ext == ".md" and raw_text is not None:
        fm = _extract_md_frontmatter_meta(raw_text)
        fm_mod = _to_iso_utc(
            fm.get("updated")
            or fm.get("updated_at")
            or fm.get("modified")
            or fm.get("effective_date")
            or fm.get("date")
        )
        fm_created = _to_iso_utc(fm.get("created") or fm.get("created_at") or fm.get("date"))
        if fm_mod:
            modified_at = fm_mod
            document_date = fm_mod
            date_source = "md_frontmatter"
        if fm_created and not created_at:
            created_at = fm_created
            if not document_date:
                document_date = fm_created
                date_source = "md_frontmatter"
        if not author and fm.get("author"):
            author = str(fm["author"])
        if not revision and fm.get("version"):
            revision = str(fm["version"])

    # 1b. DOCX / PPTX embedded core properties
    if not document_date and modified_at:
        document_date = modified_at
        date_source = f"{ext.lstrip('.')}_core_properties.modified"
    elif not document_date and created_at:
        document_date = created_at
        date_source = f"{ext.lstrip('.')}_core_properties.created"

    # 2. Filename date pattern
    fname_date = _extract_date_from_filename(filename)
    if not document_date and fname_date:
        document_date = fname_date
        date_source = "filename"

    # 3. Git commit date
    if not document_date:
        git_date = _extract_git_commit_date(file_path)
        if git_date:
            document_date = git_date
            date_source = "git_commit"

    # 4. Filesystem mtime fallback
    try:
        fs_mtime = datetime.fromtimestamp(os.path.getmtime(file_path), tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
    except OSError:
        fs_mtime = None

    if not modified_at and fs_mtime:
        modified_at = fs_mtime
    if not document_date and fs_mtime:
        document_date = fs_mtime
        date_source = "fs_mtime"

    return {
        "source_file": filename,
        "source_path": os.path.abspath(file_path),
        "created_at": created_at,
        "modified_at": modified_at,
        "document_date": document_date,
        "date_source": date_source,
        "author": author,
        "revision": revision,
        **({"web_url": remote_url} if remote_url else {}),
        **({"remote_source": remote_meta["remote_source"]} if remote_meta.get("remote_source") else {}),
    }


def load_document_metadata(extracted_text_dir: str, stem_or_filename: str) -> dict[str, Any]:
    """Load the `<stem>.meta.json` sidecar written by `process_document`, or `{}` if absent."""
    if not extracted_text_dir or not stem_or_filename:
        return {}
    stem = os.path.splitext(os.path.basename(stem_or_filename))[0]
    meta_path = os.path.join(extracted_text_dir, f"{stem}.meta.json")
    if not os.path.exists(meta_path):
        return {}
    try:
        with open(meta_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def extract_text_from_docx(file_path):
    check_zip_archive_safety(file_path)
    import docx
    doc = docx.Document(file_path)
    full_text = []
    for para in doc.paragraphs:
        if para.text.strip():
            full_text.append(para.text.strip())
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                if cell.text.strip():
                    full_text.append(cell.text.strip())
    return "\n".join(full_text)


def extract_text_from_pptx(file_path):
    check_zip_archive_safety(file_path)
    from pptx import Presentation
    prs = Presentation(file_path)
    full_text = []
    for slide in prs.slides:
        for shape in slide.shapes:
            if hasattr(shape, "text") and shape.text.strip():
                full_text.append(shape.text.strip())
    return "\n".join(full_text)


def process_document(file_path, output_dir, *, input_meta: dict[str, Any] | None = None):
    filename = os.path.basename(file_path)
    print(f"Processing: {filename}")

    text = ""
    embedded_meta: dict[str, Any] = {}
    try:
        lower_path = file_path.lower()
        if lower_path.endswith(".docx"):
            check_zip_archive_safety(file_path)
            import docx
            doc = docx.Document(file_path)
            embedded_meta = _extract_docx_core_properties(doc)
            full_text = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
            for table in doc.tables:
                for row in table.rows:
                    for cell in row.cells:
                        if cell.text.strip():
                            full_text.append(cell.text.strip())
            text = "\n".join(full_text)
        elif lower_path.endswith(".pptx"):
            check_zip_archive_safety(file_path)
            from pptx import Presentation
            prs = Presentation(file_path)
            embedded_meta = _extract_pptx_core_properties(prs)
            full_text = []
            for slide in prs.slides:
                for shape in slide.shapes:
                    if hasattr(shape, "text") and shape.text.strip():
                        full_text.append(shape.text.strip())
            text = "\n".join(full_text)
        elif lower_path.endswith((".txt", ".md")):
            with open(file_path, "r", encoding="utf-8") as f:
                text = f.read()
        else:
            print(f"Skipping unsupported format: {filename}")
            return None
    except SecurityError:
        raise
    except Exception as e:
        print(f"Error reading {filename}: {e}")
        return None

    if not text:
        print(f"No text extracted from {filename}")
        return None

    os.makedirs(output_dir, exist_ok=True)
    stem = os.path.splitext(filename)[0]
    output_path = os.path.join(output_dir, stem + ".txt")
    meta_path = os.path.join(output_dir, stem + ".meta.json")

    with open(output_path, "w", encoding="utf-8") as f:
        f.write(text)

    meta = extract_document_metadata(file_path, embedded_meta=embedded_meta, raw_text=text)
    if input_meta:
        for k in ("input_name", "input_description", "structuring_mode"):
            if input_meta.get(k) is not None:
                meta[k] = input_meta[k]
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)

    print(
        f"Successfully extracted text to {output_path}"
        + (f" (date={meta['document_date']} via {meta['date_source']})" if meta.get("document_date") else "")
    )
    return meta


def main():
    parser = argparse.ArgumentParser(description="Extract text from business docs.")
    parser.add_argument("--project", required=True, help="Path to project.yaml")
    args = parser.parse_args()

    cfg = load_config(args.project)

    output_dir = cfg.extracted_text_dir
    doc_inputs = [d for d in getattr(cfg, "document_inputs", []) if getattr(d, "enabled", True)]
    docs_list = list(getattr(cfg, "documentation_list", []) or [])

    if not doc_inputs and not docs_list:
        print("[*] No document inputs found.")
        return

    os.makedirs(output_dir, exist_ok=True)
    seen_files: set[str] = set()

    def _walk_and_extract(target_path: str, meta_info: dict[str, Any] | None = None) -> None:
        if not target_path or not os.path.exists(target_path):
            return
        if os.path.isfile(target_path):
            abs_f = os.path.abspath(target_path)
            if abs_f not in seen_files:
                seen_files.add(abs_f)
                process_document(abs_f, output_dir, input_meta=meta_info)
        elif os.path.isdir(target_path):
            for root, _, files in os.walk(target_path):
                for filename in sorted(files):
                    abs_f = os.path.abspath(os.path.join(root, filename))
                    if abs_f not in seen_files:
                        seen_files.add(abs_f)
                        process_document(abs_f, output_dir, input_meta=meta_info)

    # 1. Process configured inputs.documents (each carries its own name, description, structuring_mode)
    for di in doc_inputs:
        _walk_and_extract(
            di.path,
            meta_info={
                "input_name": di.name,
                "input_description": di.description,
                "structuring_mode": di.structuring_mode,
            },
        )

    # 2. Process any additional documentation_list entries not already covered above
    for doc_item in docs_list:
        _walk_and_extract(doc_item, meta_info=None)


if __name__ == "__main__":
    main()
