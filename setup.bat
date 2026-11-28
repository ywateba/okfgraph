@echo off
echo ============================================================
echo  OKFGraph Knowledge Base - Environment Setup
echo ============================================================
echo.

REM Check if Python is installed
python --version >nul 2>&1
if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] Python is not installed or not on your PATH.
    echo Please install Python 3.10+ from https://www.python.org/downloads/
    pause
    exit /b 1
)

echo [1/3] Creating virtual environment...
python -m venv venv
if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] Failed to create virtual environment.
    pause
    exit /b 1
)

echo [2/3] Installing dependencies from requirements.txt...
venv\Scripts\pip.exe install -r requirements.txt
if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] Failed to install dependencies.
    pause
    exit /b 1
)

echo.
echo [3/3] Setup complete!
echo.
echo ============================================================
echo  NEXT STEPS:
echo ============================================================
echo  1. Open the .env file and fill in your API keys:
echo       JIRA_EMAIL=your-email@example.com
echo       JIRA_API_TOKEN=your-jira-token
echo       GEMINI_API_KEY=your-gemini-key  (if using Gemini)
echo       OPENAI_API_KEY=your-openai-key  (if using OpenAI)
echo       ANTHROPIC_API_KEY=your-key      (if using Claude)
echo.
echo  2. Open llm_config.json and set your preferred provider:
echo       "active_provider": "ollama"    (free, runs locally)
echo       "active_provider": "gemini"    (requires GEMINI_API_KEY)
echo       "active_provider": "openai"    (requires OPENAI_API_KEY)
echo       "active_provider": "anthropic" (requires ANTHROPIC_API_KEY)
echo.
echo  3. To query the knowledge base (no internet needed with Ollama):
echo       venv\Scripts\python.exe src\chat_graph_rag.py "your question here"
echo.
echo  4. To update the knowledge base (needs Jira credentials):
echo       venv\Scripts\python.exe src\update_kb.py --days 7
echo.
pause
