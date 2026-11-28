"""
okfgraph
Multi-Hop GraphRAG & Code-to-Requirement Intelligence Platform
"""

__version__ = "1.0.0"

from okfgraph.core.config import ProjectConfig, load_config
from okfgraph.core.llm_factory import get_chat_model, get_embeddings
