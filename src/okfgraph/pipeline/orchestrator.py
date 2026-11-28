"""
run_pipeline.py
Master orchestrator to run the complete OKFGraph pipeline from start to finish.
"""
import os
import sys
import subprocess
import argparse


def run_script(cmd, cwd=None):
    print(f"\n{'='*60}")
    print(f"[*] Running: {' '.join(cmd)}")
    print(f"{'='*60}\n")
    result = subprocess.run(cmd, cwd=cwd)
    if result.returncode != 0:
        print(f"[!] Script failed with exit code {result.returncode}")
        sys.exit(result.returncode)


def _has_stored_tickets(cfg) -> bool:
    try:
        from okfgraph.tickets.store import open_store
        store = open_store(cfg)
        return bool(store.load_all())
    except Exception:
        return False


def main():
    parser = argparse.ArgumentParser(description="Run the OKFGraph pipeline.")
    parser.add_argument("--project", required=True, help="Path to project.yaml")
    parser.add_argument("--start", type=int, default=1, help="Phase to start at (1-6)")
    parser.add_argument("--stop", type=int, default=6, help="Phase to stop at (1-6)")
    parser.add_argument(
        "--structuring-mode",
        choices=["llm", "deterministic", "hybrid"],
        default=None,
        help="Override inputs.business.structuring_mode for Phase 2",
    )
    args = parser.parse_args()

    project_arg = ["--project", args.project]

    python_exe = sys.executable
    base_dir = os.path.dirname(os.path.abspath(__file__))
    root_dir = os.path.dirname(base_dir)

    sys.path.insert(0, os.path.dirname(root_dir))
    from okfgraph.core.config import load_config
    cfg = load_config(args.project)

    print(f"[*] Starting Knowledge Base Pipeline for {cfg.project_name}...")
    print(f"[*] Executing phases {args.start} to {args.stop}")

    if args.start <= 1 <= args.stop:
        if cfg.has_tickets:
            run_script([python_exe, "-m", "okfgraph.tickets.sync"] + project_arg)
        else:
            print("[*] Skipping Phase 1 (Tickets) - No ticket sources configured in project.yaml")

    if args.start <= 2 <= args.stop:
        if cfg.documentation_list:
            run_script([python_exe, "-m", "okfgraph.ingestion.business.extractor"] + project_arg)
            structurer_cmd = [python_exe, "-m", "okfgraph.ingestion.business.structurer"] + project_arg
            if args.structuring_mode:
                structurer_cmd += ["--mode", args.structuring_mode]
            run_script(structurer_cmd)
            run_script([python_exe, "-m", "okfgraph.ingestion.business.summary"] + project_arg)
        else:
            print("[*] Skipping Phase 2 (Business Logic) - No documentation found")

    if args.start <= 3 <= args.stop:
        if cfg.has_tickets or _has_stored_tickets(cfg):
            run_script([python_exe, "-m", "okfgraph.docs.features"] + project_arg)
        else:
            print("[*] Skipping Phase 3 (Feature Docs) - No ticket sources configured")

    if args.start <= 4 <= args.stop:
        # We always run Phase 4 to build the base JSON files, even if empty.
        run_script([python_exe, "-m", "okfgraph.docs.concepts"] + project_arg)
        run_script([python_exe, "-m", "okfgraph.graph.knowledge_base"] + project_arg)
        run_script([python_exe, "-m", "okfgraph.graph.builder"] + project_arg)
        # Phase 4B: Cross-link generated Markdown documentation
        run_script([python_exe, "-m", "okfgraph.docs.crosslink"] + project_arg)

    if args.start <= 5 <= args.stop:
        if cfg.source_code_repo:
            from okfgraph.ingestion.code.registry import resolve_code_extractor
            import json

            extractor = resolve_code_extractor(getattr(cfg, "file_extensions", None))
            if extractor.name == "graphify" and getattr(cfg, "use_graphify", True):
                # Phase 5A: Run Graphify (deterministic AST extraction, local, free)
                run_script([python_exe, "-m", "okfgraph.ingestion.code.graphify_runner"] + project_arg)
                # Phase 5B: Import Graphify graph into our knowledge graph format
                run_script([python_exe, "-m", "okfgraph.ingestion.code.graphify_importer"] + project_arg)
            else:
                print(f"[*] Running code extractor plugin '{extractor.name}' on: {cfg.source_code_repo}")
                code_graph = extractor.extract(cfg.source_code_repo, cfg)
                out_file = cfg.knowledge_graph_json
                os.makedirs(os.path.dirname(os.path.abspath(out_file)), exist_ok=True)
                existing = {"metadata": {}, "nodes": [], "edges": []}
                if os.path.exists(out_file):
                    with open(out_file, "r", encoding="utf-8") as f:
                        existing = json.load(f)
                existing_ids = {n.get("id") for n in existing.get("nodes", [])}
                for n in code_graph.get("nodes", []):
                    if n.get("id") and n["id"] not in existing_ids:
                        existing.setdefault("nodes", []).append(n)
                        existing_ids.add(n["id"])
                existing_edges = {
                    (e.get("source"), e.get("target"), e.get("type", e.get("relationship", "related_to")))
                    for e in existing.get("edges", [])
                }
                for e in code_graph.get("edges", []):
                    key = (e.get("source"), e.get("target"), e.get("type", e.get("relationship", "related_to")))
                    if key not in existing_edges:
                        existing.setdefault("edges", []).append(e)
                        existing_edges.add(key)
                with open(out_file, "w", encoding="utf-8") as f:
                    json.dump(existing, f, indent=2)

            # Phase 5C: Link Business Rules & Entities to Code Components
            run_script([python_exe, "-m", "okfgraph.graph.linker"] + project_arg)

    if args.start <= 6 <= args.stop:
        if os.path.exists(cfg.knowledge_base_json):
            run_script([python_exe, "-m", "okfgraph.docs.portal"] + project_arg)
        run_script([python_exe, "-m", "okfgraph.docs.export.orchestrator"] + project_arg)

    print("\n[+] Full Pipeline Execution Complete!")


if __name__ == "__main__":
    main()
