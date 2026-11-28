"""
run_graphify.py
Runs the Graphify CLI on the project's source code repository to produce
a deterministic AST-based graph.json of the codebase structure.
"""
import os
import sys
import subprocess
import argparse
import shutil


def main():
    parser = argparse.ArgumentParser(description="Run Graphify on a project's source code.")
    parser.add_argument("--project", required=True, help="Path to project.yaml")
    parser.add_argument("--force", action="store_true", help="Force full re-scan")
    args = parser.parse_args()

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from config import load_config
    cfg = load_config(args.project)

    if not cfg.source_code_repo:
        print("[!] No source_code_repo defined in project.yaml")
        sys.exit(1)

    if not os.path.isdir(cfg.source_code_repo):
        print(f"[!] Source repo path does not exist: {cfg.source_code_repo}")
        sys.exit(1)

    output_dir = cfg.graphify_output_dir
    os.makedirs(output_dir, exist_ok=True)

    # Build the graphify extract command
    cmd = [
        sys.executable, "-m", "graphify",
        "extract", cfg.source_code_repo,
        "--code-only",          # Local AST only, no LLM API calls
        "--out", os.path.dirname(output_dir),  # Graphify appends graphify-out/ itself
    ]

    if args.force:
        cmd.append("--force")

    print(f"[*] Running Graphify on: {cfg.source_code_repo}")
    print(f"[*] Output directory: {output_dir}")
    print(f"[*] Command: {' '.join(cmd)}")

    result = subprocess.run(cmd, cwd=cfg.source_code_repo)

    if result.returncode != 0:
        print(f"[!] Graphify exited with code {result.returncode}")
        sys.exit(result.returncode)

    # Verify graph.json was created
    graph_json = os.path.join(output_dir, "graph.json")
    if os.path.exists(graph_json):
        size = os.path.getsize(graph_json)
        print(f"[+] Graphify complete! graph.json ({size:,} bytes) at: {graph_json}")
    else:
        print(f"[!] Warning: graph.json not found at expected path: {graph_json}")
        # Try to find it in the default graphify-out location
        alt_path = os.path.join(cfg.source_code_repo, "graphify-out", "graph.json")
        if os.path.exists(alt_path):
            print(f"[*] Found graph.json at default location: {alt_path}")
            shutil.copy2(alt_path, graph_json)
            print(f"[+] Copied to: {graph_json}")
        else:
            print("[!] Could not locate graph.json anywhere. Graphify may have failed silently.")
            sys.exit(1)


if __name__ == "__main__":
    main()
