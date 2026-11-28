"""
export_docs.py
Unified Documentation Exporter for OKFGraph.
Exports Markdown documentation into:
1. Interlinked static HTML portal (with search, sidebar, responsive styling).
2. Microsoft Word (.docx) documents (both consolidated Master Manual and individual files).
"""

import os
import sys
import argparse
from config import load_config
from export_html import generate_html_portal
from export_docx import generate_docx_exports

def main():
    parser = argparse.ArgumentParser(description="Export OKFGraph documentation to HTML and Word (.docx).")
    parser.add_argument("--project", "-p", required=True, help="Path to project.yaml")
    parser.add_argument("--format", "-f", choices=["html", "docx", "all"], default="all",
                        help="Export format: html, docx, or all (default: all)")
    parser.add_argument("--version", "-v", help="Documentation version override (e.g. 1.0.0)")
    parser.add_argument("--html-out", help="Custom output directory for HTML portal")
    parser.add_argument("--docx-out", help="Custom output directory for DOCX files")
    args = parser.parse_args()

    cfg = load_config(args.project)
    version = args.version or getattr(cfg, "export_version", "1.0.0")

    print(f"\n{'='*65}")
    print(f"[*] OKFGraph Documentation Exporter")
    print(f"[*] Project: {cfg.project_name} | Version: v{version}")
    print(f"[*] Format:  {args.format.upper()}")
    print(f"{'='*65}\n")

    html_count = 0
    docx_count = 0

    if args.format in ("html", "all"):
        print("[*] Exporting linked HTML portal...")
        html_count = generate_html_portal(cfg, output_dir=args.html_out, version=version)
        print()

    if args.format in ("docx", "all"):
        print("[*] Exporting Word (.docx) documents...")
        docx_count = generate_docx_exports(cfg, output_dir=args.docx_out, version=version)
        print()

    print(f"{'='*65}")
    print(f"[+] Documentation Export Complete!")
    if html_count:
        html_dir = args.html_out or getattr(cfg, "exported_html_dir", "artifacts/exported_html")
        print(f"    - HTML Portal: {os.path.abspath(html_dir)}")
        print(f"      Open: file:///{os.path.abspath(os.path.join(html_dir, 'index.html')).replace(chr(92), '/')}")
    if docx_count:
        docx_dir = args.docx_out or getattr(cfg, "exported_docx_dir", "artifacts/exported_docx")
        print(f"    - Word Docs:   {os.path.abspath(docx_dir)}")
    print(f"{'='*65}\n")

if __name__ == "__main__":
    main()
