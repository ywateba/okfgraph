"""
crosslink_markdown.py
Scans generated Markdown files (features and concepts) and cross-links them by title.
"""

import os
import re
import sys
import argparse
from config import load_config

def get_markdown_files(directory):
    if not directory or not os.path.exists(directory):
        return []
    return [os.path.join(directory, f) for f in os.listdir(directory) if f.endswith(".md")]

def extract_title(filepath):
    """Extracts the first H1 heading from a markdown file."""
    with open(filepath, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line.startswith("# "):
                return line[2:].strip()
    # Fallback to filename without extension
    return os.path.splitext(os.path.basename(filepath))[0].replace("-", " ").title()

def create_crosslinks(text, target_title, target_rel_link):
    """
    Replaces plain text occurrences of target_title with a Markdown link.
    Skips occurrences inside existing links, code blocks, inline code, and headings.
    """
    # Tokenize the text to separate "protected" markdown elements from normal text
    # This regex matches:
    # 1. Code blocks: ```...```
    # 2. Inline code: `...`
    # 3. Markdown links: [...](...)
    # 4. HTML tags: <...>
    # 5. Headings: ^#+ ...$
    
    # We use a pattern that captures these protected blocks so we can split by them
    pattern = re.compile(r'(```.*?```|`[^`\n]+`|\[[^\]]+\]\([^)]+\)|<[^>]+>|^#+ .*$)', re.DOTALL | re.MULTILINE)
    
    parts = pattern.split(text)
    
    # The title matching should be case-insensitive, but whole-word bounded
    escaped_title = re.escape(target_title)
    # \b matches word boundary. We use (?i) for case-insensitive.
    title_pattern = re.compile(r'\b(' + escaped_title + r')\b', re.IGNORECASE)
    
    for i in range(len(parts)):
        # Every even index is normal text. Every odd index is a protected block.
        if i % 2 == 0:
            # Replace target_title with a markdown link, preserving the original casing of the matched text
            parts[i] = title_pattern.sub(rf'[\1]({target_rel_link})', parts[i])
            
    return "".join(parts)

def main():
    parser = argparse.ArgumentParser(description="Cross-link Markdown files.")
    parser.add_argument("--project", required=True, help="Path to project.yaml")
    args = parser.parse_args()

    cfg = load_config(args.project)
    
    # 1. Collect all documents
    docs = []
    
    features = get_markdown_files(cfg.markdown_features_dir)
    for f in features:
        docs.append({
            "path": f,
            "title": extract_title(f),
            "folder": os.path.basename(cfg.markdown_features_dir),
            "filename": os.path.basename(f)
        })
        
    concepts = get_markdown_files(cfg.markdown_concepts_dir)
    for c in concepts:
        docs.append({
            "path": c,
            "title": extract_title(c),
            "folder": os.path.basename(cfg.markdown_concepts_dir),
            "filename": os.path.basename(c)
        })
        
    if not docs:
        print("[*] No Markdown files found to cross-link.")
        return

    print(f"[*] Found {len(docs)} Markdown files. Building cross-links...")
    
    # Sort docs by title length descending.
    # This prevents partial replacements (e.g. replacing "User" before "User Authentication")
    docs.sort(key=lambda x: len(x["title"]), reverse=True)
    
    links_created = 0
    
    # 2. Process each document
    for current_doc in docs:
        with open(current_doc["path"], "r", encoding="utf-8") as f:
            original_text = f.read()
            
        modified_text = original_text
        
        for target_doc in docs:
            if current_doc["path"] == target_doc["path"]:
                continue
                
            # If target title is too short (e.g., less than 4 chars), skip to avoid noisy links
            if len(target_doc["title"]) < 4:
                continue
                
            # Calculate relative link path
            if current_doc["folder"] == target_doc["folder"]:
                rel_link = target_doc["filename"]
            else:
                rel_link = f"../{target_doc['folder']}/{target_doc['filename']}"
                
            # Check if the title is even in the text (case insensitive) before running heavy regex
            if target_doc["title"].lower() in modified_text.lower():
                modified_text = create_crosslinks(modified_text, target_doc["title"], rel_link)
                
        if modified_text != original_text:
            with open(current_doc["path"], "w", encoding="utf-8") as f:
                f.write(modified_text)
            links_created += 1

    print(f"[+] Cross-linking complete! Updated {links_created} files.")

if __name__ == "__main__":
    main()
