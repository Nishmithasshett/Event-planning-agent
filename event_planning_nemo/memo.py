"""
Memory Storage Tool for Event Planning Agent
"""

import json
import os
from typing import Dict, Any, List, Optional
from datetime import datetime

from pydantic import BaseModel
from nat.cli.register_workflow import register_function
from nat.builder.function_info import FunctionInfo
from nat.builder.builder import Builder
from nat.data_models.function import FunctionBaseConfig


class MemoryConfig(
    FunctionBaseConfig,
    name="memory_storage",
):
    storage_path: str = "./conversation_memory.json"
    max_history: int = 10


class MemoryInput(BaseModel):
    action: str
    message: Optional[str] = ""
    role: Optional[str] = "user"
    query: Optional[str] = ""


@register_function(config_type=MemoryConfig)
async def memory_storage(
    config: MemoryConfig,
    builder: Builder,
):
    def load_memory() -> List[Dict]:
        if os.path.exists(config.storage_path):
            try:
                with open(config.storage_path, 'r') as f:
                    return json.load(f)
            except (json.JSONDecodeError, FileNotFoundError):
                return []
        return []

    def save_memory(history: List[Dict]):
        storage_dir = os.path.dirname(config.storage_path)
        if storage_dir:
            os.makedirs(storage_dir, exist_ok=True)
        with open(config.storage_path, 'w') as f:
            json.dump(history[-config.max_history:], f, indent=2)

    async def _inner(memory_input: MemoryInput) -> Dict[str, Any]:
        """
        Manage conversation memory. Actions: save, recall, search, clear
        """
        action = memory_input.action
        history = load_memory()

        if action == "save":
            history.append({
                "role": memory_input.role,
                "content": memory_input.message,
                "timestamp": datetime.now().isoformat()
            })
            save_memory(history)
            return {"success": True, "message": "Memory saved", "total_messages": len(history)}

        elif action == "recall":
            return {"success": True, "history": history[-5:], "total_messages": len(history)}

        elif action == "search":
            if not memory_input.query:
                return {"success": False, "error": "Query required for search"}
            results = [m for m in history if memory_input.query.lower() in m["content"].lower()]
            return {"success": True, "results": results, "count": len(results)}

        elif action == "clear":
            save_memory([])
            return {"success": True, "message": "Memory cleared"}

        return {"success": False, "error": f"Unknown action: {action}"}

    yield FunctionInfo.from_fn(
        _inner,
        description="Manage conversation memory. Actions: save, recall, search, clear",
    )
