import os
import json
import sys
from typing import Callable, Optional, List, Any

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

# Optional active MCP sampling bridge callback: (prompt_text: str, system_prompt: Optional[str], temperature: float) -> str
_MCP_SAMPLING_HANDLER: Optional[Callable[[str, Optional[str], float], str]] = None


class MCPOnlyEnforcementError(RuntimeError):
    """Raised when direct LLM calls are blocked because OKFGraph is configured for MCP-only LLM interactions."""


class _MCPResponse:
    def __init__(self, content: str):
        self.content = content


class MCPBridgeChatModel:
    """
    LangChain-compatible ChatModel wrapper that routes all LLM invocations through
    the OKFGraph MCP Server instead of calling external LLM APIs directly.
    """

    def __init__(self, temperature: float = 0.0):
        self.temperature = temperature

    def invoke(self, messages: Any, **kwargs: Any) -> _MCPResponse:
        if _MCP_SAMPLING_HANDLER is None:
            raise MCPOnlyEnforcementError(
                "Direct LLM calls are disabled (`active_provider='mcp'` / `enforce_mcp_only=true`). "
                "All LLM interactions for creating or querying the graph must go through the OKFGraph MCP Server tools "
                "(e.g., `extract_raw_documents`, `get_raw_document_text`, `submit_structured_document`, "
                "`upsert_graph_knowledge`, `build_and_reload_graph`, `search_graph_context`)."
            )

        system_parts: List[str] = []
        user_parts: List[str] = []
        if isinstance(messages, str):
            user_parts.append(messages)
        elif isinstance(messages, list):
            for m in messages:
                role = getattr(m, "type", None) or (m.get("role") if isinstance(m, dict) else "user")
                content = getattr(m, "content", None) if not isinstance(m, dict) else m.get("content", "")
                if role in ("system", "SystemMessage"):
                    system_parts.append(str(content))
                else:
                    user_parts.append(str(content))
        else:
            user_parts.append(str(messages))

        prompt_text = "\n\n".join(user_parts)
        system_prompt = "\n\n".join(system_parts) if system_parts else None
        reply = _MCP_SAMPLING_HANDLER(prompt_text, system_prompt, self.temperature)
        return _MCPResponse(content=reply)


def register_mcp_sampling_handler(handler: Optional[Callable[[str, Optional[str], float], str]]) -> None:
    """Register or clear a callback that forwards LLM prompts through an active MCP server session."""
    global _MCP_SAMPLING_HANDLER
    _MCP_SAMPLING_HANDLER = handler


def is_mcp_only_mode(cfg: Optional[dict] = None) -> bool:
    """Return True if llm_config.json or environment enforces routing all LLM calls through MCP."""
    if os.environ.get("OKFGRAPH_MCP_ONLY", "").lower() in ("1", "true", "yes"):
        return True
    active_cfg = cfg if cfg is not None else config
    if not active_cfg:
        return False
    return bool(
        active_cfg.get("enforce_mcp_only", False)
        or active_cfg.get("active_provider") == "mcp"
    )


def load_env(path=None):
    cfg = {}
    candidates = []
    if path:
        candidates.append(path)
    candidates.append(os.path.join(os.getcwd(), ".env"))
    candidates.append(os.path.join(REPO_ROOT, ".env"))

    for p in candidates:
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        cfg[k.strip()] = v.strip().strip("\"'")
            # Update os.environ so LangChain and clients pick up keys automatically
            for k, v in cfg.items():
                if k not in os.environ:
                    os.environ[k] = v
            break
    return cfg

def load_config(path=None):
    candidates = []
    if path:
        candidates.append(path)
    candidates.append(os.path.join(os.getcwd(), "llm_config.json"))
    candidates.append(os.path.join(REPO_ROOT, "llm_config.json"))

    for p in candidates:
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as f:
                return json.load(f)
    return None

# Ensure env variables are loaded when this module is imported
env = load_env()
config = load_config()

def _get_api_key(settings):
    param = settings.get("api_key_param")
    if not param:
        return None
    return os.environ.get(param) or os.environ.get(param.upper())

def get_chat_model(temperature=0.0, json_mode=False):
    """
    Returns a configured LangChain ChatModel based on llm_config.json.
    When `active_provider == 'mcp'` or `enforce_mcp_only == true`, routes strictly through MCP.
    """
    if is_mcp_only_mode():
        return MCPBridgeChatModel(temperature=temperature)

    if not config:
        print("[!] llm_config.json not found.")
        sys.exit(1)
        
    provider = config.get("active_provider", "ollama")
    if provider == "mcp":
        return MCPBridgeChatModel(temperature=temperature)

    settings = config.get("providers", {}).get(provider, {})
    model_name = settings.get("chat_model")
    
    if provider == "gemini":
        from langchain_google_genai import ChatGoogleGenerativeAI
        api_key = _get_api_key(settings)
        if not api_key:
            print(f"[!] {settings.get('api_key_param')} not found in .env or environment")
            sys.exit(1)
        return ChatGoogleGenerativeAI(model=model_name, temperature=temperature, google_api_key=api_key)
        
    elif provider == "anthropic":
        from langchain_anthropic import ChatAnthropic
        api_key = _get_api_key(settings)
        if not api_key:
            print(f"[!] {settings.get('api_key_param')} not found in .env")
            sys.exit(1)
        return ChatAnthropic(model=model_name, temperature=temperature, anthropic_api_key=api_key)
        
    elif provider == "openai":
        from langchain_openai import ChatOpenAI
        api_key = _get_api_key(settings)
        if not api_key:
            print(f"[!] {settings.get('api_key_param')} not found in .env")
            sys.exit(1)
        return ChatOpenAI(model=model_name, temperature=temperature, openai_api_key=api_key)
        
    elif provider.startswith("deepseek"):
        from langchain_openai import ChatOpenAI
        api_key = _get_api_key(settings)
        if not api_key:
            print(f"[!] {settings.get('api_key_param')} not found in .env")
            sys.exit(1)
        base_url = settings.get("base_url", "https://api.deepseek.com")
        return ChatOpenAI(model=model_name, temperature=temperature, openai_api_key=api_key, base_url=base_url)
        
    elif provider == "ollama":
        from langchain_ollama import ChatOllama
        base_url = settings.get("base_url", "http://localhost:11434")
        num_ctx = settings.get("num_ctx", 8192)
        ollama_kwargs = {
            "model": model_name,
            "temperature": temperature,
            "base_url": base_url,
            "num_ctx": num_ctx,
        }
        if json_mode:
            ollama_kwargs["format"] = "json"
        return ChatOllama(**ollama_kwargs)
        
    else:
        print(f"[!] Unknown active_provider '{provider}' in llm_config.json")
        sys.exit(1)


def get_all_chat_models(temperature=0.0):
    """
    Returns a list of configured LangChain ChatModels (deepseek, gemini, openai, anthropic).
    When `active_provider == 'mcp'` or `enforce_mcp_only == true`, returns `[MCPBridgeChatModel]`.
    """
    if is_mcp_only_mode():
        return [MCPBridgeChatModel(temperature=temperature)]

    if not config:
        print("[!] llm_config.json not found.")
        sys.exit(1)
        
    models = []
    providers_config = config.get("providers", {})
    
    # Ordered by cost (cheapest first)
    cost_order = ["ollama", "deepseek", "deepseek-flash", "deepseek-pro", "gemini", "openai", "anthropic"]
    
    for provider_name in cost_order:
        settings = providers_config.get(provider_name)
        if not settings: continue
        if settings.get("active") is False: continue
        
        if provider_name == "ollama":
            from langchain_ollama import ChatOllama
            base_url = settings.get("base_url", "http://localhost:11434")
            model_name = settings.get("chat_model", "llama3.1")
            num_ctx = settings.get("num_ctx", 8192)
            try:
                models.append(ChatOllama(model=model_name, temperature=temperature, base_url=base_url, num_ctx=num_ctx))
                print(f"  [+] Initialised Ollama model ({model_name}, num_ctx={num_ctx})")
            except Exception as e:
                print(f"[!] Failed to init Ollama: {e}")
            continue
            
        api_key = _get_api_key(settings)
        if not api_key: continue
        
        model_name = settings.get("chat_model")
        
        if provider_name.startswith("deepseek"):
            from langchain_openai import ChatOpenAI
            base_url = settings.get("base_url", "https://api.deepseek.com")
            try:
                models.append(ChatOpenAI(model=model_name, temperature=temperature, openai_api_key=api_key, base_url=base_url, max_retries=0, timeout=60.0))
                print(f"  [+] Initialised DeepSeek model ({model_name})")
            except Exception as e:
                print(f"[!] Failed to init DeepSeek: {e}")
                
        elif provider_name == "gemini":
            from langchain_google_genai import ChatGoogleGenerativeAI
            try:
                models.append(ChatGoogleGenerativeAI(model=model_name, temperature=temperature, google_api_key=api_key, max_retries=0))
                print(f"  [+] Initialised Gemini model ({model_name})")
            except Exception as e:
                print(f"[!] Failed to init Gemini: {e}")
                
        elif provider_name == "openai":
            from langchain_openai import ChatOpenAI
            try:
                models.append(ChatOpenAI(model=model_name, temperature=temperature, openai_api_key=api_key, max_retries=0))
                print(f"  [+] Initialised OpenAI model ({model_name})")
            except Exception as e:
                print(f"[!] Failed to init OpenAI: {e}")
                
        elif provider_name == "anthropic":
            from langchain_anthropic import ChatAnthropic
            try:
                models.append(ChatAnthropic(model=model_name, temperature=temperature, anthropic_api_key=api_key, max_retries=0))
                print(f"  [+] Initialised Anthropic model ({model_name})")
            except Exception as e:
                print(f"[!] Failed to init Anthropic: {e}")
                
    if not models:
        print("[!] No models could be initialized.")
        sys.exit(1)
        
    return models


def get_embeddings():
    """
    Returns a configured LangChain Embeddings model based on llm_config.json
    """
    if not config:
        print("[!] llm_config.json not found.")
        sys.exit(1)
        
    provider = config.get("embedding_provider") or config.get("active_provider", "ollama")
    
    if provider in ["deepseek", "deepseek-pro", "anthropic"]:
        print(f"[i] Provider '{provider}' lacks native embeddings in this setup. Falling back to 'ollama' for embeddings.")
        provider = "ollama"
        
    settings = config.get("providers", {}).get(provider, {})
    model_name = settings.get("embedding_model")
    
    if provider == "gemini":
        from langchain_google_genai import GoogleGenerativeAIEmbeddings
        api_key = _get_api_key(settings)
        return GoogleGenerativeAIEmbeddings(model=model_name, google_api_key=api_key)
        
    elif provider == "openai":
        from langchain_openai import OpenAIEmbeddings
        api_key = _get_api_key(settings)
        return OpenAIEmbeddings(model=model_name, openai_api_key=api_key)
        
    elif provider == "ollama":
        from langchain_ollama import OllamaEmbeddings
        base_url = settings.get("base_url", "http://localhost:11434")
        return OllamaEmbeddings(model=model_name, base_url=base_url)
        
    elif provider == "anthropic":
        print("[!] Anthropic does not provide native embeddings models (yet). Please use OpenAI, Gemini, or Ollama for embeddings.")
        sys.exit(1)
        
    else:
        print(f"[!] Unknown active_provider '{provider}' in llm_config.json")
        sys.exit(1)
