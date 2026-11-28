#!/bin/bash
# ============================================================
#  OKFGraph Knowledge Base - Environment Setup (Linux/macOS)
# ============================================================

set -e

# Check Python
if ! command -v python3 &> /dev/null; then
    echo "[ERROR] python3 is not installed. Please install Python 3.10+."
    exit 1
fi

echo "[1/3] Creating virtual environment..."
python3 -m venv venv

echo "[2/3] Installing dependencies..."
venv/bin/pip install -r requirements.txt

echo ""
echo "[3/3] Setup complete!"
echo ""
echo "============================================================"
echo " NEXT STEPS:"
echo "============================================================"
echo "  1. Fill in your credentials in .env"
echo "  2. Set your preferred provider in llm_config.json"
echo "  3. Query the KB:"
echo "       venv/bin/python src/chat_graph_rag.py \"your question\""
echo "  4. Update the KB:"
echo "       venv/bin/python src/update_kb.py --days 7"
echo "============================================================"
